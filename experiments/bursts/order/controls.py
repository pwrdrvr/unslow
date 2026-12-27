"""Make the join traversal an independent variable. Validate each returned index."""
from pathlib import Path
root=Path("examples")
work=(root/'shared/work.rs').read_text()
template=(root/'compare.rs').read_text()
loop="for (start, child) in children.drain(..) {"
assert work.count(loop)==1
for order in ["reverse","scramble"]:
    if order=="reverse":
        before='for (start, child) in children.drain(..).rev() {'
        oracle="let index=base+len-1-(ordinal-base);"
    else:
        before='''let len=children.len();
                if len>1 {
                    let mut seed=261_318u64;
                    for j in (1..len).rev() {
                        seed=seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
                        children.swap(j,((seed>>32) as usize)%(j+1));
                    }
                }
                '''+loop
        oracle='''if ordinal==base {
                visits.clear();
                visits.extend(base..base+len);
                let mut seed=261_318u64;
                for j in (1..len).rev() {
                    seed=seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
                    visits.swap(j,((seed>>32) as usize)%(j+1));
                }
            }
            let index=visits[ordinal-base];'''
    code=template.replace('include!("shared/work.rs")',f'include!("shared/{order}.rs")')
    prefix='assert_eq!(client,0); assert_eq!(s.clients,1); assert_eq!(s.case,Case::Fanout);'
    if order=='scramble':
        prefix+=' let mut visits=Vec::with_capacity(s.width);'
    code=code.replace("for (ordinal, job) in batch",prefix+"\n        for (ordinal, job) in batch")
    assert code.count("let index = client + s.clients * ordinal;")==1
    code=code.replace("let index = client + s.clients * ordinal;",
        "let base=ordinal/s.width*s.width; let len=s.width.min(s.jobs-base);"+oracle)
    (root/'shared'/(order+'.rs')).write_text(work.replace(loop,before))
    (root/(order+'.rs')).write_text(code)
