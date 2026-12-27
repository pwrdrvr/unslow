use crate::{Config, Instant, Route, cart, costs, emit, expect, percentile, usage::Usage};
use bytes::Bytes;
use http_body_util::{BodyExt, Full, combinators::UnsyncBoxBody};
use hyper::{Request, Response, body::Incoming, header, service::service_fn};
use hyper_util::rt::TokioIo;
use serde_json::json;
use std::{
    convert::Infallible,
    sync::{
        Arc,
        atomic::{AtomicU64, Ordering},
    },
};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::{Barrier, Mutex, oneshot};
use tokio::task::JoinSet;

type Body = UnsyncBoxBody<Bytes, hyper::Error>;

// The secondary placement experiment assigns each connection to one current-thread
// runtime for life. The controller accepts and distributes sockets, but doesn't
// own their readiness registrations after the transfer.
struct Shards {
    handles: Vec<tokio::runtime::Handle>,
    stops: Vec<oneshot::Sender<()>>,
    threads: Vec<std::thread::JoinHandle<()>>,
}

impl Shards {
    fn start(count: usize) -> Self {
        let mut handles = Vec::new();
        let mut stops = Vec::new();
        let mut threads = Vec::new();
        for _ in 0..count {
            let (ready, started) = std::sync::mpsc::sync_channel(1);
            let (stop, done) = oneshot::channel::<()>();
            threads.push(std::thread::spawn(move || {
                let rt = tokio::runtime::Builder::new_current_thread()
                    .enable_all()
                    .build()
                    .unwrap();
                assert_eq!(rt.metrics().num_workers(), 1);
                ready.send(rt.handle().clone()).unwrap();
                rt.block_on(done).unwrap();
            }));
            handles.push(started.recv().unwrap());
            stops.push(stop);
        }
        Self {
            handles,
            stops,
            threads,
        }
    }

    fn get(&self, index: usize) -> Option<&tokio::runtime::Handle> {
        let n = self.handles.len();
        (n != 0).then(|| &self.handles[index % n])
    }

    fn stop(self) {
        for stop in self.stops {
            stop.send(()).unwrap();
        }
        for thread in self.threads {
            thread.join().unwrap();
        }
    }
}

pub fn run(cfg: Config, workers: usize, caller: bool, client: bool, sharded: bool) {
    let shards = Shards::start(if sharded { workers } else { 0 });
    let mut builder = if caller || sharded {
        tokio::runtime::Builder::new_current_thread()
    } else {
        let mut builder = tokio::runtime::Builder::new_multi_thread();
        builder.worker_threads(workers);
        builder
    };
    let rt = builder.enable_all().build().unwrap();
    assert_eq!(
        rt.metrics().num_workers(),
        if sharded { 1 } else { workers }
    );
    if client {
        rt.block_on(call(cfg, &shards));
    } else {
        rt.block_on(listen(cfg, &shards));
    }
    shards.stop();
}

fn verify_worker() {
    assert_eq!(unslow::worker_id().is_some(), OWNER, "wrong scheduler");
}

fn blob(size: usize, seed: usize) -> Bytes {
    (0..size)
        .map(|i| (seed * 29 + i * 17 + (i >> 8) * 31 + 23) as u8)
        .collect::<Vec<_>>()
        .into()
}

fn full(data: Bytes) -> Body {
    Full::new(data).map_err(|e| match e {}).boxed_unsync()
}

struct Connection {
    cfg: Config,
    prices: Option<Mutex<TcpStream>>,
    data: Bytes,
    calls: AtomicU64,
}

impl Connection {
    async fn quote(&self, req: Incoming) -> Bytes {
        let data = req.collect().await.unwrap().to_bytes();
        let order: cart::Order = serde_json::from_slice(&data).unwrap();
        let lines = {
            let mut connection = self.prices.as_ref().unwrap().lock().await;
            order.lookup(&mut connection).await
        };
        let (mut gross, mut rebate) = (0, 0);
        if self.cfg.route == Route::Fork {
            let mut jobs = JoinSet::new();
            for line in lines {
                jobs.spawn(async move { line.totals() });
            }
            while let Some(done) = jobs.join_next().await {
                let (a, b) = done.unwrap();
                gross += a;
                rebate += b;
            }
        } else {
            for line in lines {
                let (a, b) = line.totals();
                gross += a;
                rebate += b;
            }
        }
        order.finish(gross, rebate)
    }

    async fn handle(self: Arc<Self>, req: Request<Incoming>) -> Result<Response<Body>, Infallible> {
        let cfg = self.cfg;
        if self.calls.fetch_add(1, Ordering::Relaxed) == 0 {
            verify_worker();
        }
        assert_eq!(req.uri().path(), cfg.route.path());
        let verb = if cfg.route == Route::Download {
            "GET"
        } else {
            "POST"
        };
        assert_eq!(req.method().as_str(), verb);
        let mut response = Response::builder();
        if let Some(id) = req.headers().get("x-sequence") {
            response = response.header("x-sequence", id);
        }
        if matches!(cfg.route, Route::Echo | Route::Upload) {
            assert_eq!(
                req.headers()[header::CONTENT_LENGTH]
                    .to_str()
                    .unwrap()
                    .parse::<usize>()
                    .unwrap(),
                cfg.size
            );
        }
        let mut incoming = req.into_body();
        let result = match cfg.route {
            // Hand Hyper the incoming stream directly. No collect or cached reply.
            Route::Echo => response
                .header(header::CONTENT_LENGTH, cfg.size)
                .body(incoming.boxed_unsync()),
            Route::Upload => {
                let mut len = 0;
                while let Some(frame) = incoming.frame().await {
                    let data = frame.unwrap().into_data().unwrap();
                    assert_eq!(&self.data[len..len + data.len()], data.as_ref());
                    len += data.len();
                }
                assert_eq!(len, cfg.size);
                response.body(full(Bytes::from_static(b"ok")))
            }
            Route::Download => response.body(full(self.data.clone())),
            Route::Quote | Route::Fork => response
                .header(header::CONTENT_TYPE, "application/json")
                .body(full(self.quote(incoming).await)),
            Route::Prices => unreachable!(),
        };
        Ok(result.unwrap())
    }
}

async fn connect(port: u16) -> TcpStream {
    let stream = TcpStream::connect(("127.0.0.1", port)).await.unwrap();
    stream.set_nodelay(true).unwrap();
    stream
}

async fn serve(s: TcpStream, cfg: Config, data: Bytes) -> u64 {
    let prices = if cfg.route.cart() {
        Some(Mutex::new(connect(cfg.port).await))
    } else {
        None
    };
    let state = Arc::new(Connection {
        cfg,
        prices,
        data,
        calls: AtomicU64::new(0),
    });
    let handler = state.clone();
    hyper::server::conn::http1::Builder::new()
        .keep_alive(true)
        .serve_connection(
            TokioIo::new(s),
            service_fn(move |request| handler.clone().handle(request)),
        )
        .await
        .unwrap();
    state.calls.load(Ordering::Relaxed)
}

async fn listen(cfg: Config, shards: &Shards) {
    let listener = TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
    let data = blob(cfg.size, 0);
    let prices = Arc::new(cart::Prices::new());
    let (quit, mut closing) = oneshot::channel();
    let control = std::thread::spawn(move || {
        expect("start");
        let before = Usage::now();
        emit(json!({"started":true}));
        expect("stop");
        emit(costs(Usage::now().since(before)));
        expect("quit");
        quit.send(()).unwrap();
    });
    emit(json!({"port":listener.local_addr().unwrap().port(),"owner":OWNER}));
    let mut tasks = JoinSet::new();
    let mut connections = 0u64;
    loop {
        tokio::select! {
            _=&mut closing => break,
            accepted=listener.accept()=>{
                let stream=accepted.unwrap().0;
                stream.set_nodelay(true).unwrap();
                let bytes=data.clone();
                let db=prices.clone();
                if let Some(handle) = shards.get(connections as usize) {
                    let socket = stream.into_std().unwrap();
                    tasks.spawn_on(async move {
                        verify_worker();
                        let stream = TcpStream::from_std(socket).unwrap();
                        serve(stream,cfg,bytes).await
                    },handle);
                } else {
                    tasks.spawn(async move{
                        verify_worker();
                        if cfg.route==Route::Prices {db.serve(stream).await}
                        else {serve(stream,cfg,bytes).await}
                    });
                }
                connections+=1;
            }
        }
    }
    // All tasks have been admitted and the controller has ended the timed
    // window. Summarize the existing per-socket counters without any new
    // synchronization on the request path.
    let (mut calls, mut min, mut max, mut singletons) = (0, u64::MAX, 0, 0_u64);
    while let Some(done) = tasks.join_next().await {
        let n = done.unwrap();
        calls += n;
        min = min.min(n);
        max = max.max(n);
        singletons += u64::from(n <= 1);
    }
    control.join().unwrap();
    emit(
        json!({"connections":connections,"calls":calls,"min_calls":min.min(calls),
        "max_calls":max, "at_most_one_call":singletons}),
    );
}

struct Phase {
    warm: Barrier,
    begin: Barrier,
    end: Barrier,
    close: Barrier,
}

type Sender = hyper::client::conn::http1::SendRequest<Full<Bytes>>;

async fn exchange(tx: &mut Sender, route: Route, id: usize, req: &Bytes, answer: &Bytes) {
    let call = Request::builder()
        .uri(route.path())
        .method(if route == Route::Download {
            "GET"
        } else {
            "POST"
        })
        .header(header::HOST, "localhost")
        .header("x-sequence", id)
        .body(Full::new(req.clone()))
        .unwrap();
    tx.ready().await.unwrap();
    let response = tx.send_request(call).await.unwrap();
    assert_eq!(response.status(), 200);
    assert_eq!(
        response.headers()["x-sequence"]
            .to_str()
            .unwrap()
            .parse::<usize>()
            .unwrap(),
        id
    );
    let mut body = response.into_body();
    let mut offset = 0;
    while let Some(part) = body.frame().await {
        let bytes = part.unwrap().into_data().unwrap();
        assert_eq!(&answer[offset..offset + bytes.len()], bytes.as_ref());
        offset += bytes.len();
    }
    assert_eq!(offset, answer.len());
}

fn fixtures(cfg: Config, lane: usize) -> Vec<(Bytes, Bytes)> {
    match cfg.route {
        Route::Upload => vec![(blob(cfg.size, 0), Bytes::from_static(b"ok"))],
        Route::Download => vec![(Bytes::new(), blob(cfg.size, 0))],
        Route::Echo => (0..2)
            .map(|phase| {
                let data = blob(cfg.size, lane * 2 + phase);
                (data.clone(), data)
            })
            .collect(),
        Route::Quote | Route::Fork => (0..64)
            .map(|i| cart::fixture((lane * 64 + i) as u64))
            .collect(),
        Route::Prices => unreachable!(),
    }
}

struct Samples {
    latencies: Vec<u64>,
    sent: u64,
    received: u64,
    ids: u64,
}

const WARM: usize = 8;

async fn lane(cfg: Config, n: usize, phase: Arc<Phase>) -> Samples {
    verify_worker();
    let samples = fixtures(cfg, n);
    let io = TokioIo::new(connect(cfg.port).await);
    let (mut tx, connection) = hyper::client::conn::http1::handshake(io).await.unwrap();
    let drive = tokio::spawn(async move {
        verify_worker();
        connection.await.unwrap()
    });
    for i in 0..WARM {
        let (body, answer) = &samples[i % samples.len()];
        exchange(
            &mut tx,
            cfg.route,
            cfg.jobs + i * cfg.lanes + n,
            body,
            answer,
        )
        .await;
    }
    let count = cfg.jobs / cfg.lanes;
    let mut data = Samples {
        latencies: Vec::with_capacity(count),
        sent: 0,
        received: 0,
        ids: 0,
    };
    phase.warm.wait().await;
    phase.begin.wait().await;
    for i in 0..count {
        let (body, answer) = &samples[i % samples.len()];
        let key = i * cfg.lanes + n;
        let start = Instant::now();
        exchange(&mut tx, cfg.route, key, body, answer).await;
        data.latencies.push(start.elapsed().as_nanos() as u64);
        data.sent += body.len() as u64;
        data.received += answer.len() as u64;
        data.ids += key as u64;
    }
    phase.end.wait().await;
    phase.close.wait().await;
    drop(tx);
    drive.await.unwrap();
    data
}

async fn call(cfg: Config, shards: &Shards) {
    let barrier = || Barrier::new(cfg.lanes + 1);
    let phase = Arc::new(Phase {
        warm: barrier(),
        begin: barrier(),
        end: barrier(),
        close: barrier(),
    });
    let mut tasks = JoinSet::new();
    for n in 0..cfg.lanes {
        let client = lane(cfg, n, phase.clone());
        if let Some(handle) = shards.get(n) {
            tasks.spawn_on(client, handle);
        } else {
            tasks.spawn(client);
        }
    }
    phase.warm.wait().await;
    emit(json!({"warm":cfg.lanes*WARM,"owner":OWNER}));
    expect("start");
    let before = Usage::now();
    let start = Instant::now();
    phase.begin.wait().await;
    phase.end.wait().await;
    let elapsed = start.elapsed().as_nanos() as u64;
    let usage = Usage::now().since(before);
    emit(json!({"elapsed_ns":elapsed,"costs":costs(usage)}));
    expect("quit");
    phase.close.wait().await;
    let mut times = Vec::with_capacity(cfg.jobs);
    let (mut sent, mut received, mut ids) = (0, 0, 0);
    while let Some(done) = tasks.join_next().await {
        let data = done.unwrap();
        sent += data.sent;
        received += data.received;
        ids += data.ids;
        times.extend(data.latencies);
    }
    assert_eq!(times.len(), cfg.jobs);
    assert_eq!(ids, (cfg.jobs * (cfg.jobs - 1) / 2) as u64);
    times.sort_unstable();
    emit(
        json!({"jobs":times.len(),"sent":sent,"received":received,"ids":ids,
        "p50_ns":percentile(&times,500),"p99_ns":percentile(&times,990),
        "p999_ns":percentile(&times,999),"max_ns":times.last().unwrap()}),
    );
}
