//! Interval process accounting from getrusage(RUSAGE_SELF).
use std::mem::MaybeUninit;

#[derive(Clone, Copy)]
pub struct Usage {
    pub user_us: u64,
    pub sys_us: u64,
    pub voluntary: u64,
    pub involuntary: u64,
    pub switches: u64,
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
        let switches = voluntary + involuntary;
        Self {
            user_us: micros(raw.ru_utime),
            sys_us: micros(raw.ru_stime),
            voluntary,
            involuntary,
            switches,
        }
    }

    pub fn since(self, earlier: Self) -> Self {
        Self {
            user_us: self.user_us - earlier.user_us,
            sys_us: self.sys_us - earlier.sys_us,
            voluntary: self.voluntary - earlier.voluntary,
            involuntary: self.involuntary - earlier.involuntary,
            switches: self.switches - earlier.switches,
        }
    }
}
