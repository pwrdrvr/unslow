# Every tested setting in the frozen performance gate

Read alongside the [method, limits and conclusions](PERFORMANCE.md). Changes are paired percentages of cost, with the original noise floors. Negative values favor Unslow. Each row uses only the matched launches for that case. A dash means there is no comparable metric.

**Loss** means at least one confirmed regression. **Open** means at least one unresolved comparison with no confirmed loss. **Gain** requires all bounds to clear the improvement thresholds. **Inside** requires all intervals to fit inside both limits. **Within** covers the other settings that meet all upper bounds. The last column includes every confirmed regression, including secondary latencies and fairness metrics absent from the change columns.

[All bounds, sample counts and individual decisions](results/gate.csv) · [Per-setting summary](results/cells.csv) · [Two focused probes outside this gate](results/focused.csv)

## Individual metrics

| Suite | Gain | Inside | Within | Open | Loss | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| probes | 151 | 91 | 68 | 278 | 72 | 660 |
| criterion | 4 | 0 | 1 | 2 | 0 | 7 |
| http | 1 | 38 | 1 | 41 | 15 | 96 |

## Scheduler probes

| Case | Workers | Result | CPU | Wall | p99 | p99.9 | Over limit |
| --- | ---: | --- | ---: | ---: | ---: | ---: | --- |
| blocking | 1 | Open | +3.8 | +0.4 | −1.0 | +7.8 | — |
| blocking | 2 | Open | −19.3 | −6.3 | −6.4 | +0.5 | — |
| blocking | 4 | Within | −37.3 | −11.6 | −13.0 | −42.1 | — |
| blocking | 12 | Open | −37.8 | −10.4 | −10.8 | −34.7 | — |
| burst | 1 | Open | −16.9 | −0.3 | −1.3 | +41.2 | — |
| burst | 2 | Open | +5.6 | +0.4 | +11.3 | +52.7 | — |
| burst | 4 | Open | +1.9 | +0.2 | −6.7 | +53.6 | — |
| burst | 12 | Loss | +75.9 | +1.6 | +48.5 | +21.6 | cpu |
| cancel | 1 | Open | +4.6 | +4.6 | +7.8 | −1.2 | — |
| cancel | 2 | Open | −67.1 | −43.9 | −64.0 | −24.6 | — |
| cancel | 4 | Gain | −84.9 | −64.0 | −69.1 | −61.9 | — |
| cancel | 12 | Within | −76.9 | −45.0 | −67.5 | −57.8 | — |
| chain | 1 | Loss | +39.3 | +39.6 | +22.1 | +17.2 | cpu, p50, p99, wall |
| chain | 2 | Loss | −56.8 | −38.9 | −77.5 | −43.2 | p50 |
| chain | 4 | Loss | −51.5 | −30.6 | −75.5 | −35.2 | p50 |
| chain | 12 | Loss | −52.0 | −32.3 | −77.2 | −37.3 | p50 |
| cpu | 1 | Inside | −0.4 | −0.4 | −0.5 | −1.6 | — |
| cpu | 2 | Open | +0.3 | −0.6 | −0.7 | −3.1 | — |
| cpu | 4 | Open | +1.1 | +1.1 | +1.7 | +3.6 | — |
| cpu | 12 | Within | −2.8 | −36.9 | −79.0 | −79.6 | — |
| double | 1 | Inside | −0.8 | −1.0 | −0.1 | +0.4 | — |
| double | 2 | Loss | −1.1 | +2.2 | +2.8 | +25.7 | p50 |
| double | 4 | Open | −5.7 | +0.6 | +146.1 | +53.1 | — |
| double | 12 | Open | ≈0 | +3.6 | +20.4 | +65.3 | — |
| earlier | 1 | Open | −36.6 | ≈0 | +3.2 | +16.1 | — |
| earlier | 2 | Open | −38.6 | ≈0 | −3.2 | −13.1 | — |
| earlier | 4 | Open | −41.5 | ≈0 | +5.3 | +17.1 | — |
| earlier | 12 | Open | −39.0 | ≈0 | −5.9 | +1.9 | — |
| frames | 1 | Open | −1.9 | −1.9 | −40.6 | −42.7 | — |
| frames | 2 | Open | −1.2 | −1.1 | −51.4 | −54.6 | — |
| frames | 4 | Open | −1.1 | +7.0 | −53.5 | −60.2 | — |
| frames | 12 | Open | +0.2 | −0.3 | −51.9 | +0.1 | — |
| handoff | 1 | Open | −9.0 | −1.1 | −0.5 | +48.1 | — |
| handoff | 2 | Open | −29.5 | −3.4 | −4.0 | −13.3 | — |
| handoff | 4 | Open | −37.6 | −2.1 | −1.0 | −6.3 | — |
| handoff | 12 | Open | −42.1 | −1.3 | +1.9 | +15.7 | — |
| idle | 1 | Within | −6.1 | — | — | — | — |
| idle | 2 | Open | +4.9 | — | — | — | — |
| idle | 4 | Open | −13.1 | — | — | — | — |
| idle | 12 | Open | −11.7 | — | — | — | — |
| inject | 1 | Within | +0.1 | ≈0 | −54.1 | −65.6 | — |
| inject | 2 | Open | −22.8 | ≈0 | −3.0 | −13.2 | — |
| inject | 4 | Open | −20.2 | ≈0 | +21.6 | +121.2 | — |
| inject | 12 | Loss | −22.1 | ≈0 | +25.9 | +247.7 | p999 |
| lanes | 1 | Loss | +32.9 | +32.9 | +39.9 | +9.2 | cpu, p50, p99, wall |
| lanes | 2 | Loss | +52.4 | +51.5 | +36.5 | +29.6 | cpu, p50, p99, wall |
| lanes | 4 | Loss | +36.1 | +40.9 | −10.8 | +24.8 | cpu, p50, p999, wall |
| lanes | 12 | Loss | +31.3 | +16.2 | −7.2 | −3.7 | cpu, p50, wall |
| local | 1 | Open | +2.4 | +2.4 | +5.3 | +7.1 | — |
| local | 2 | Open | −61.1 | −35.4 | −37.9 | −6.6 | — |
| local | 4 | Open | −82.0 | −57.2 | −47.6 | −32.2 | — |
| local | 12 | Open | −77.1 | −45.2 | −40.9 | −15.2 | — |
| mixed | 1 | Inside | −0.1 | −0.1 | −0.3 | +1.2 | — |
| mixed | 2 | Loss | −5.9 | +7.7 | +26.7 | +58.6 | p999, p99, secondary p999, secondary p99 |
| mixed | 4 | Open | −6.4 | +3.9 | +14.9 | +62.7 | — |
| mixed | 12 | Loss | +16.2 | −29.8 | −60.7 | −52.8 | cpu |
| mutex | 1 | Open | −25.4 | −25.4 | −23.9 | +7.1 | — |
| mutex | 2 | Open | −80.7 | −71.2 | −69.2 | −33.6 | — |
| mutex | 4 | Open | −75.3 | −57.5 | −61.0 | −21.7 | — |
| mutex | 12 | Gain | −85.3 | −72.4 | −73.1 | −47.3 | — |
| overflow | 1 | Open | −3.5 | −3.5 | −0.7 | −0.5 | — |
| overflow | 2 | Open | −53.6 | −39.8 | −38.0 | −40.7 | — |
| overflow | 4 | Open | −78.4 | −57.8 | −40.3 | −37.0 | — |
| overflow | 12 | Within | −77.4 | −61.2 | −55.2 | −57.8 | — |
| paced | 1 | Loss | +1.8 | ≈0 | −11.4 | −2.4 | secondary p50, secondary p999, secondary p99 |
| paced | 2 | Loss | −26.2 | ≈0 | +53.8 | +15.1 | secondary p50, secondary p999, secondary p99 |
| paced | 4 | Loss | −20.1 | ≈0 | +8.6 | +2.2 | secondary p50 |
| paced | 12 | Loss | −23.7 | ≈0 | +24.3 | +0.1 | secondary p50 |
| phase | 1 | Loss | +5.9 | +5.9 | +0.3 | −0.1 | cpu, wall |
| phase | 2 | Loss | −15.8 | −8.0 | +1.1 | +2.5 | delay fraction |
| phase | 4 | Loss | −14.7 | −6.2 | +2.7 | +4.3 | delay fraction |
| phase | 12 | Loss | −14.4 | −6.1 | +1.3 | +3.0 | delay fraction |
| ping | 1 | Loss | +36.7 | +36.7 | +8.0 | +5.4 | cpu, p50, wall |
| ping | 2 | Loss | −54.0 | −34.6 | −87.2 | −78.6 | p50 |
| ping | 4 | Loss | −51.9 | −32.2 | −87.0 | −83.1 | p50 |
| ping | 12 | Loss | −52.4 | −32.1 | −86.7 | −79.4 | p50 |
| refresh | 1 | Open | −1.7 | −2.1 | −2.1 | +5.0 | — |
| refresh | 2 | Open | +7.2 | +6.4 | +10.5 | ≈0 | — |
| refresh | 4 | Open | +5.8 | +10.5 | +10.1 | +4.8 | — |
| refresh | 12 | Open | −1.3 | −1.9 | −9.6 | +0.1 | — |
| remote | 1 | Open | −42.8 | −45.9 | −27.2 | −19.2 | — |
| remote | 2 | Open | −49.6 | −34.8 | −19.2 | −23.9 | — |
| remote | 4 | Open | −45.8 | −23.0 | −17.8 | +2.3 | — |
| remote | 12 | Open | −52.9 | −34.2 | −8.6 | +4.7 | — |
| renew | 1 | Open | −0.4 | −0.6 | −0.5 | −5.2 | — |
| renew | 2 | Open | −4.1 | −4.7 | −0.4 | +5.6 | — |
| renew | 4 | Open | −11.7 | −8.3 | −4.4 | −12.4 | — |
| renew | 12 | Open | −8.5 | −6.1 | −6.5 | −0.1 | — |
| selfwake | 1 | Open | +12.0 | +12.0 | +14.7 | +14.7 | — |
| selfwake | 2 | Loss | −36.4 | +15.7 | +7.9 | +38.9 | p999 |
| selfwake | 4 | Loss | −64.6 | +1.1 | +21.6 | +51.0 | p50 |
| selfwake | 12 | Loss | −60.1 | +8.2 | +19.8 | +7.8 | p50 |
| single | 1 | Inside | −1.2 | −1.3 | −0.2 | −0.5 | — |
| single | 2 | Loss | −1.1 | +2.0 | +5.2 | +16.7 | p50 |
| single | 4 | Open | −3.3 | +1.9 | +3.1 | +2.7 | — |
| single | 12 | Loss | +1.7 | +4.4 | +700.3 | +20.4 | p99 |
| tcp | 1 | Loss | +160.8 | +81.0 | +101.7 | +119.2 | cpu, p50, p999, p99, wall |
| tcp | 2 | Loss | +81.2 | +50.1 | +34.5 | +50.6 | cpu |
| tcp | 4 | Loss | +9.4 | +37.9 | +56.4 | +49.5 | wall |
| tcp | 12 | Loss | +24.2 | +50.2 | +45.8 | +26.1 | p99 |
| tighten | 1 | Open | −5.6 | −5.7 | −7.2 | −42.7 | — |
| tighten | 2 | Open | −1.6 | −1.5 | −4.3 | −0.2 | — |
| tighten | 4 | Open | −1.4 | −1.6 | +1.5 | −3.1 | — |
| tighten | 12 | Open | −3.4 | −4.3 | −8.5 | −13.0 | — |
| timer | 1 | Loss | +44.4 | +1.1 | +8.1 | +9.3 | cpu |
| timer | 2 | Open | −17.4 | +0.7 | +2.7 | +1.4 | — |
| timer | 4 | Open | −24.7 | +1.0 | +1.0 | +8.6 | — |
| timer | 12 | Open | +13.3 | +1.7 | +3.0 | +14.4 | — |
| tiny | 1 | Open | +3.6 | +3.6 | −1.4 | −7.1 | — |
| tiny | 2 | Gain | −71.9 | −57.4 | −67.9 | −33.7 | — |
| tiny | 4 | Within | −66.1 | −47.4 | −63.6 | −34.1 | — |
| tiny | 12 | Within | −72.0 | −52.5 | −57.2 | −27.0 | — |
| tree | 1 | Open | +2.1 | +2.1 | −7.2 | −12.4 | — |
| tree | 2 | Gain | −68.3 | −46.0 | −62.0 | −57.4 | — |
| tree | 4 | Within | −81.1 | −58.1 | −62.8 | −62.1 | — |
| tree | 12 | Within | −70.4 | −36.9 | −56.9 | −57.1 | — |
| uds | 1 | Loss | +255.4 | +112.9 | +191.3 | +201.9 | cpu, p50, p999, p99, wall |
| uds | 2 | Loss | +160.8 | +106.5 | +94.4 | +80.8 | cpu, p50, wall |
| uds | 4 | Loss | +51.1 | +26.1 | +23.0 | +20.6 | cpu |
| uds | 12 | Open | +42.0 | +26.2 | +6.3 | +49.5 | — |
| watchdog | 1 | Open | −58.1 | −58.1 | −54.9 | −40.1 | — |
| watchdog | 2 | Gain | −76.4 | −64.4 | −70.2 | −64.1 | — |
| watchdog | 4 | Open | −17.4 | −12.1 | −14.6 | −0.9 | — |
| watchdog | 12 | Open | −67.6 | −55.6 | −67.4 | −61.0 | — |
| yield | 1 | Open | +2.4 | +2.4 | +7.1 | +24.7 | — |
| yield | 2 | Open | −48.9 | −8.1 | +4.7 | +16.7 | — |
| yield | 4 | Open | −79.3 | −36.8 | −29.6 | −11.8 | — |
| yield | 12 | Open | −77.2 | −31.3 | −30.4 | −24.3 | — |

## Criterion

| Case | Workers | Result | Time | Over limit |
| --- | ---: | --- | ---: | --- |
| chained_spawn | 4 | Gain | −34.5 | — |
| ping_pong | 4 | Within | −16.8 | — |
| spawn_many_local | 4 | Open | −9.3 | — |
| spawn_many_remote_busy1 | 4 | Gain | −58.7 | — |
| spawn_many_remote_busy2 | 4 | Gain | −75.3 | — |
| spawn_many_remote_idle | 4 | Gain | −34.1 | — |
| yield_many | 4 | Open | −12.2 | — |

## Fixed-rate HTTP

Case names include offered requests per second and persistent connections. Wall time includes pacing. The same stock client drove both servers.

| Case | Workers | Result | CPU | Wall | p99 | Over limit |
| --- | ---: | --- | ---: | ---: | ---: | --- |
| downstream/4000/64 | 1 | Open | +23.0 | ≈0 | −0.6 | — |
| downstream/4000/64 | 4 | Loss | +29.5 | ≈0 | −0.3 | cpu |
| downstream/4000/64 | 12 | Open | +25.9 | ≈0 | −0.3 | — |
| echo/4000/16 | 1 | Open | +27.0 | ≈0 | +0.6 | — |
| echo/4000/16 | 4 | Loss | +63.6 | ≈0 | +25.1 | cpu |
| echo/4000/16 | 12 | Loss | +109.9 | ≈0 | +83.6 | cpu, p50, p99 |
| fork/10000/16 | 1 | Loss | +16.7 | ≈0 | −12.5 | cpu |
| fork/10000/16 | 4 | Loss | −11.0 | ≈0 | +71.1 | p50 |
| fork/10000/16 | 12 | Open | −28.5 | ≈0 | +40.4 | — |
| mixed/10000/100 | 1 | Loss | +12.3 | +0.1 | +0.3 | cpu |
| mixed/10000/100 | 4 | Open | +3.5 | +0.2 | +0.5 | — |
| mixed/10000/100 | 12 | Open | +19.0 | +0.5 | +6.1 | — |
| ping/15000/16 | 1 | Open | +34.8 | ≈0 | +1.4 | — |
| ping/15000/16 | 4 | Loss | +110.5 | ≈0 | +103.2 | cpu, p99 |
| ping/15000/16 | 12 | Loss | +111.6 | ≈0 | +90.9 | cpu, p99 |
| ping/60000/64 | 1 | Loss | +31.0 | ≈0 | +19.3 | cpu |
| ping/60000/64 | 4 | Open | +1.3 | ≈0 | +111.5 | — |
| ping/60000/64 | 12 | Open | +8.6 | ≈0 | +38.0 | — |
| pipeline/600/24 | 1 | Inside | −0.7 | ≈0 | −0.8 | — |
| pipeline/600/24 | 4 | Open | +1.6 | ≈0 | +5.6 | — |
| pipeline/600/24 | 12 | Inside | +2.1 | ≈0 | +4.1 | — |
| relay/10000/16 | 1 | Loss | +47.6 | ≈0 | +63.2 | cpu |
| relay/10000/16 | 4 | Loss | +30.4 | ≈0 | +234.1 | p99 |
| relay/10000/16 | 12 | Open | −20.7 | ≈0 | +40.8 | — |
