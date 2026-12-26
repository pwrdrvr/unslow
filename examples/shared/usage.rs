//! Interval process accounting from getrusage(RUSAGE_SELF).
use std::mem::MaybeUninit;

#[derive(Clone, Copy)]
pub struct Usage {
    pub user_us: u64,
    pub sys_us: u64,
    pub voluntary: u64,
    pub involuntary: u64,
    pub switches: u64,
    pub mach_calls: Option<u32>,
    pub unix_calls: Option<u32>,
}

impl Usage {
    pub fn now() -> Self {
        let mut record = MaybeUninit::<libc::rusage>::uninit();
        // SAFETY: getrusage initializes a properly aligned rusage on success.
        let result = unsafe { libc::getrusage(libc::RUSAGE_SELF, record.as_mut_ptr()) };
        assert_eq!(result, 0, "getrusage failed");
        // SAFETY: only read after a successful syscall.
        let raw = unsafe { record.assume_init() };
        let micros = |t: libc::timeval| (t.tv_sec as u64) * 1_000_000 + t.tv_usec as u64;
        let voluntary = raw.ru_nvcsw as u64;
        let involuntary = raw.ru_nivcsw as u64;
        #[cfg(target_os = "macos")]
        let (mach_calls, unix_calls, switches) = task_events();
        #[cfg(not(target_os = "macos"))]
        let switches = voluntary + involuntary;
        #[cfg(not(target_os = "macos"))]
        let (mach_calls, unix_calls) = (None, None);
        Self {
            user_us: micros(raw.ru_utime),
            sys_us: micros(raw.ru_stime),
            voluntary,
            involuntary,
            switches,
            mach_calls,
            unix_calls,
        }
    }

    pub fn since(self, earlier: Self) -> Self {
        Self {
            user_us: self.user_us - earlier.user_us,
            sys_us: self.sys_us - earlier.sys_us,
            voluntary: self.voluntary - earlier.voluntary,
            involuntary: self.involuntary - earlier.involuntary,
            switches: self.switches - earlier.switches,
            mach_calls: self
                .mach_calls
                .zip(earlier.mach_calls)
                .map(|(a, b)| a.wrapping_sub(b)),
            unix_calls: self
                .unix_calls
                .zip(earlier.unix_calls)
                .map(|(a, b)| a.wrapping_sub(b)),
        }
    }
}

#[cfg(target_os = "macos")]
fn task_events() -> (Option<u32>, Option<u32>, u64) {
    // mach/task_info.h, TASK_EVENTS_INFO: eight integer_t fields. Mach and
    // Unix entries are separate counters. The last field is total switches.
    let mut fields = [0i32; 8];
    let mut count = fields.len() as u32;
    // SAFETY: the count matches the array in natural_t units. Keep all FFI
    // in the benchmark on the same pinned libc bindings.
    #[allow(
        deprecated,
        reason = "libc exposes the platform task port for this benchmark"
    )]
    let status =
        unsafe { libc::task_info(libc::mach_task_self(), 2, fields.as_mut_ptr(), &mut count) };
    assert_eq!((status, count), (0, 8));
    (
        Some(fields[5] as u32),
        Some(fields[6] as u32),
        fields[7] as u32 as u64,
    )
}
