"""Additional names for linked scheduler_probe bodies. No inference from inlined Arc instructions."""
import re
import sys
sys.path.insert(0,sys.argv[1])
import inspect_native as dis

original=dis.name
def selected(raw):
    s=dis.normalize(raw)
    matched=original(raw)
    if matched:
        return matched
    if re.fullmatch(r'<unslow::task::Task<.+> as (?:alloc|std)::task::(?:wake::)?Wake>::wake(?:_by_ref)?',s):
        return 'Wake::'+s.rsplit("::",1)[-1]
    if 'unslow::task::Task<' in s and ('waker::wake::<' in s or 'waker::wake_by_ref::<' in s):
        return "waker::wake_by_ref" if "wake_by_ref" in s else "waker::wake"
    if 'unslow::scheduler::Core' in s and ('::drive' in s or '::work' in s):
        if 'drop_in_place' not in s and 'drop_glue' not in s:
            return 'worker-containing-symbol'
    return None

dis.name=selected
dis.main()
