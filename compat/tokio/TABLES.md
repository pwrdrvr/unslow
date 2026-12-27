# Every tested setting in the frozen performance gate

Read alongside the [method, limits and conclusions](PERFORMANCE.md). Changes are paired percentages of cost, with the original noise floors. Negative values favor Unslow. Each row uses only the matched launches for that case. A dash means there is no comparable metric.

**Loss** means at least one confirmed regression. **Open** means at least one unresolved comparison with no confirmed loss. **Gain** requires all bounds to clear the improvement thresholds. **Inside** requires all intervals to fit inside both limits. **Within** covers the other settings that meet all upper bounds. The last column includes every confirmed regression, including secondary latencies and fairness metrics absent from the change columns.

[All bounds, sample counts and individual decisions](results/gate.csv) · [Per-setting summary](results/cells.csv) · [Two focused probes outside this gate](results/focused.csv)

## Individual metrics

| Suite | Gain | Inside | Within | Open | Loss | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| probes | 160 | 78 | 57 | 280 | 85 | 660 |
| criterion | 3 | 0 | 1 | 2 | 1 | 7 |
| http | 3 | 43 | 0 | 28 | 22 | 96 |

## Scheduler probes

| Case | Workers | Result | CPU | Wall | p99 | p99.9 | Over limit |
| --- | ---: | --- | ---: | ---: | ---: | ---: | --- |
| blocking | 1 | Open | +9.2 | +1.9 | +2.9 | +0.3 | — |
| blocking | 2 | Open | −8.5 | −6.4 | −2.8 | −4.4 | — |
| blocking | 4 | Open | −20.8 | −9.5 | −9.6 | −18.0 | — |
| blocking | 12 | Within | −24.3 | −9.2 | −8.5 | −26.8 | — |
| burst | 1 | Open | −13.3 | −0.8 | −2.4 | −30.9 | — |
| burst | 2 | Open | +5.5 | −0.3 | +10.6 | +27.5 | — |
| burst | 4 | Open | +18.1 | +0.6 | +22.6 | +61.7 | — |
| burst | 12 | Loss | +100.3 | +3.5 | +98.8 | +88.5 | cpu, p50, p999, p99 |
| cancel | 1 | Open | +9.0 | +9.0 | −23.5 | −6.9 | — |
| cancel | 2 | Gain | −77.0 | −63.1 | −65.9 | −54.4 | — |
| cancel | 4 | Gain | −83.1 | −63.7 | −63.6 | −62.1 | — |
| cancel | 12 | Gain | −79.6 | −56.0 | −64.7 | −56.4 | — |
| chain | 1 | Loss | +24.7 | +24.7 | −2.8 | +11.5 | p50 |
| chain | 2 | Loss | −62.3 | −49.3 | −82.1 | −45.2 | p50 |
| chain | 4 | Open | −65.2 | −52.6 | −84.5 | −49.3 | — |
| chain | 12 | Within | −66.7 | −54.1 | −86.2 | −51.2 | — |
| cpu | 1 | Open | +0.2 | +0.2 | +0.8 | −9.9 | — |
| cpu | 2 | Open | +2.7 | +1.0 | +1.2 | +1.8 | — |
| cpu | 4 | Open | +0.7 | +1.2 | +0.8 | +4.3 | — |
| cpu | 12 | Within | −0.4 | −21.7 | −69.8 | −75.8 | — |
| double | 1 | Within | −1.3 | −0.8 | +0.1 | −0.5 | — |
| double | 2 | Loss | −0.4 | +5.4 | +311.8 | +70.9 | p50 |
| double | 4 | Loss | +0.7 | +9.3 | +286.8 | +109.2 | p50, p99, wall |
| double | 12 | Loss | +4.0 | +10.6 | +289.5 | +219.3 | p999, p99 |
| earlier | 1 | Open | −36.2 | ≈0 | −1.3 | +0.5 | — |
| earlier | 2 | Within | −31.2 | ≈0 | −2.7 | +0.6 | — |
| earlier | 4 | Open | −37.7 | ≈0 | −9.4 | −22.6 | — |
| earlier | 12 | Open | −38.5 | ≈0 | −0.4 | +1.0 | — |
| frames | 1 | Open | +1.9 | +1.8 | −17.8 | −29.5 | — |
| frames | 2 | Open | −7.9 | −7.4 | −44.1 | −43.5 | — |
| frames | 4 | Open | −4.0 | +2.7 | −50.1 | −56.3 | — |
| frames | 12 | Open | −4.0 | −8.1 | −43.6 | −0.1 | — |
| handoff | 1 | Open | −8.3 | −7.9 | −12.3 | −13.6 | — |
| handoff | 2 | Open | −14.5 | +3.2 | +9.8 | +29.2 | — |
| handoff | 4 | Open | −30.1 | −1.8 | +5.9 | +6.6 | — |
| handoff | 12 | Open | −37.1 | −4.2 | −2.4 | +0.4 | — |
| idle | 1 | Open | +0.3 | — | — | — | — |
| idle | 2 | Open | +6.2 | — | — | — | — |
| idle | 4 | Open | +2.1 | — | — | — | — |
| idle | 12 | Open | −14.2 | — | — | — | — |
| inject | 1 | Within | −1.3 | ≈0 | −64.0 | −86.2 | — |
| inject | 2 | Open | −14.8 | ≈0 | +15.1 | +5.4 | — |
| inject | 4 | Open | −17.3 | ≈0 | +23.8 | +42.9 | — |
| inject | 12 | Loss | −11.3 | ≈0 | +68.2 | +47.6 | p99 |
| lanes | 1 | Loss | +19.9 | +19.9 | +22.8 | +4.4 | cpu, p50, wall |
| lanes | 2 | Loss | +27.1 | +26.1 | −2.6 | +17.4 | cpu, p50, wall |
| lanes | 4 | Loss | +24.6 | +29.3 | −14.0 | +19.4 | cpu, p50, wall |
| lanes | 12 | Loss | +183.3 | +896.9 | +807.9 | +148.5 | cpu, p50, wall |
| local | 1 | Open | −0.4 | −0.4 | +1.1 | +12.3 | — |
| local | 2 | Open | −65.2 | −45.1 | −29.2 | +1.3 | — |
| local | 4 | Open | −75.4 | −46.7 | −28.1 | +6.3 | — |
| local | 12 | Open | −70.9 | −37.4 | −16.8 | +29.9 | — |
| mixed | 1 | Within | −0.1 | −0.1 | −1.1 | −3.0 | — |
| mixed | 2 | Open | −1.9 | +11.0 | +20.8 | +25.4 | — |
| mixed | 4 | Loss | −4.3 | +5.2 | +23.1 | +112.6 | p999, p99, secondary p999, secondary p99 |
| mixed | 12 | Loss | +9.6 | +2.2 | −53.7 | −54.9 | cpu, p50, secondary p50 |
| mutex | 1 | Gain | −48.6 | −48.6 | −49.5 | −42.5 | — |
| mutex | 2 | Gain | −77.4 | −68.4 | −62.0 | −52.3 | — |
| mutex | 4 | Gain | −83.2 | −73.8 | −72.8 | −61.7 | — |
| mutex | 12 | Open | −85.9 | −77.0 | −74.6 | −54.1 | — |
| overflow | 1 | Open | −10.0 | −10.0 | −12.1 | −12.5 | — |
| overflow | 2 | Open | −52.4 | −42.0 | −20.7 | −20.9 | — |
| overflow | 4 | Open | −67.6 | −39.5 | −16.2 | −28.0 | — |
| overflow | 12 | Open | −60.4 | −32.9 | +12.9 | ≈0 | — |
| paced | 1 | Loss | +3.3 | ≈0 | +35.9 | +54.7 | p50, secondary p50, secondary p999, secondary p99 |
| paced | 2 | Loss | −18.0 | ≈0 | +34.4 | +57.2 | p50, p99, secondary p50, secondary p999, secondary p99 |
| paced | 4 | Loss | −16.2 | ≈0 | +40.5 | +47.0 | p50, secondary p50 |
| paced | 12 | Loss | −16.0 | ≈0 | +46.7 | +73.0 | p50 |
| phase | 1 | Open | +3.3 | +3.4 | −0.4 | +1.6 | — |
| phase | 2 | Loss | −17.5 | −12.9 | +0.4 | +0.6 | delay fraction |
| phase | 4 | Loss | −18.2 | −10.7 | −0.2 | −2.6 | delay fraction |
| phase | 12 | Open | −17.1 | −9.7 | +1.5 | +4.6 | — |
| ping | 1 | Open | +12.8 | +12.8 | −11.2 | −50.7 | — |
| ping | 2 | Open | −58.6 | −44.9 | −91.2 | −86.6 | — |
| ping | 4 | Open | −62.6 | −49.1 | −90.6 | −87.8 | — |
| ping | 12 | Within | −63.2 | −49.2 | −91.1 | −87.9 | — |
| refresh | 1 | Open | −5.3 | −5.7 | −1.3 | −1.6 | — |
| refresh | 2 | Open | −1.0 | +0.7 | +17.1 | +17.3 | — |
| refresh | 4 | Open | −7.7 | −5.7 | −10.1 | −6.5 | — |
| refresh | 12 | Open | −6.7 | −3.5 | +3.8 | +0.4 | — |
| remote | 1 | Open | −2.8 | −6.2 | −4.4 | −2.5 | — |
| remote | 2 | Open | −46.7 | −37.2 | −12.4 | +15.8 | — |
| remote | 4 | Loss | −32.2 | −7.9 | +40.8 | +108.0 | p999 |
| remote | 12 | Loss | +19.3 | +68.3 | +208.3 | +228.4 | p999, p99 |
| renew | 1 | Open | −1.4 | −1.7 | −0.6 | +2.4 | — |
| renew | 2 | Open | +6.5 | +3.9 | +13.0 | +8.7 | — |
| renew | 4 | Open | −1.2 | −2.0 | +0.2 | +6.3 | — |
| renew | 12 | Open | −2.9 | −3.3 | +3.3 | +0.1 | — |
| selfwake | 1 | Open | −13.9 | −13.9 | −15.2 | −13.9 | — |
| selfwake | 2 | Open | −57.0 | −25.8 | +7.8 | +27.0 | — |
| selfwake | 4 | Loss | −59.0 | +6.4 | +36.9 | +83.6 | p50, p999, p99 |
| selfwake | 12 | Open | −66.1 | −9.7 | +47.6 | +41.7 | — |
| single | 1 | Inside | −1.0 | −0.4 | +0.2 | +3.2 | — |
| single | 2 | Loss | +0.8 | +6.1 | +355.9 | +104.0 | p50, p999, p99 |
| single | 4 | Loss | +2.8 | +10.5 | +318.9 | +214.6 | p999, p99, wall |
| single | 12 | Loss | +2.9 | +8.7 | +175.0 | +88.6 | p999, wall |
| tcp | 1 | Loss | +117.7 | +63.3 | +59.3 | +64.1 | cpu, p50, p999, p99, wall |
| tcp | 2 | Loss | +82.4 | +50.2 | +35.8 | +25.2 | cpu |
| tcp | 4 | Loss | +20.6 | +48.5 | +46.7 | +29.3 | cpu, p50, p999, p99, wall |
| tcp | 12 | Loss | +15.0 | +55.2 | +33.0 | +15.8 | p50, wall |
| tighten | 1 | Open | −13.8 | −13.7 | −16.7 | −64.3 | — |
| tighten | 2 | Open | −2.8 | −3.0 | −26.6 | −5.0 | — |
| tighten | 4 | Open | −20.9 | −19.5 | −6.3 | −4.2 | — |
| tighten | 12 | Open | −6.7 | −6.0 | −5.4 | −7.9 | — |
| timer | 1 | Open | +9.7 | +2.3 | −0.9 | +2.4 | — |
| timer | 2 | Open | +23.9 | +2.3 | +2.1 | +1.1 | — |
| timer | 4 | Loss | +30.1 | +3.2 | +4.5 | +7.7 | cpu |
| timer | 12 | Loss | +135.6 | +5.8 | +10.2 | +8.7 | cpu |
| tiny | 1 | Loss | +5.4 | +5.4 | −1.1 | +9.9 | p50 |
| tiny | 2 | Within | −67.1 | −54.5 | −70.1 | −37.1 | — |
| tiny | 4 | Gain | −75.9 | −63.2 | −71.1 | −39.3 | — |
| tiny | 12 | Open | −74.5 | −60.7 | −64.7 | −31.7 | — |
| tree | 1 | Open | −21.7 | −21.7 | −34.4 | −24.5 | — |
| tree | 2 | Gain | −75.1 | −60.0 | −57.1 | −39.6 | — |
| tree | 4 | Gain | −81.9 | −64.8 | −68.0 | −64.0 | — |
| tree | 12 | Gain | −81.6 | −65.0 | −61.7 | −45.3 | — |
| uds | 1 | Loss | +236.7 | +113.8 | +145.8 | +160.3 | cpu, p50, p999, p99, wall |
| uds | 2 | Loss | +115.4 | +45.5 | +44.1 | +50.3 | cpu, p99 |
| uds | 4 | Open | +48.5 | +19.1 | +5.4 | +23.0 | — |
| uds | 12 | Loss | +28.5 | +20.1 | +3.2 | +8.2 | cpu, wall |
| watchdog | 1 | Gain | −82.6 | −82.6 | −78.4 | −68.0 | — |
| watchdog | 2 | Gain | −77.5 | −69.0 | −74.4 | −69.2 | — |
| watchdog | 4 | Within | −29.7 | −22.4 | −26.8 | −40.8 | — |
| watchdog | 12 | Within | −26.6 | −19.4 | −26.6 | −26.4 | — |
| yield | 1 | Open | +1.0 | +0.9 | −6.4 | −7.6 | — |
| yield | 2 | Open | −68.0 | −45.2 | −42.8 | −20.2 | — |
| yield | 4 | Open | −73.6 | −32.6 | −2.2 | −8.2 | — |
| yield | 12 | Open | −84.0 | −51.7 | −39.4 | −22.8 | — |

## Criterion

| Case | Workers | Result | Time | Over limit |
| --- | ---: | --- | ---: | --- |
| chained_spawn | 4 | Within | −15.7 | — |
| ping_pong | 4 | Open | −23.2 | — |
| spawn_many_local | 4 | Gain | −37.1 | — |
| spawn_many_remote_busy1 | 4 | Gain | −66.3 | — |
| spawn_many_remote_busy2 | 4 | Gain | −73.4 | — |
| spawn_many_remote_idle | 4 | Loss | +657.9 | criterion |
| yield_many | 4 | Open | −11.4 | — |

## Fixed-rate HTTP

Case names include offered requests per second and persistent connections. Wall time includes pacing. The same stock client drove both servers.

| Case | Workers | Result | CPU | Wall | p99 | Over limit |
| --- | ---: | --- | ---: | ---: | ---: | --- |
| downstream/4000/64 | 1 | Loss | +29.5 | ≈0 | −0.1 | cpu |
| downstream/4000/64 | 4 | Loss | +53.9 | ≈0 | +0.2 | cpu |
| downstream/4000/64 | 12 | Loss | +63.8 | ≈0 | +1.5 | cpu |
| echo/4000/16 | 1 | Open | +12.0 | ≈0 | +1.0 | — |
| echo/4000/16 | 4 | Loss | +67.7 | ≈0 | +18.9 | cpu |
| echo/4000/16 | 12 | Loss | +67.5 | ≈0 | +14.4 | cpu, p50, p99 |
| fork/10000/16 | 1 | Loss | +13.8 | ≈0 | +2.7 | cpu |
| fork/10000/16 | 4 | Loss | −19.0 | ≈0 | +44.7 | p50, p99 |
| fork/10000/16 | 12 | Loss | −20.0 | ≈0 | +53.6 | p50, p99 |
| mixed/10000/100 | 1 | Loss | +24.9 | ≈0 | +0.1 | cpu |
| mixed/10000/100 | 4 | Open | +2.4 | +0.1 | +0.7 | — |
| mixed/10000/100 | 12 | Open | −5.4 | ≈0 | +0.3 | — |
| ping/15000/16 | 1 | Loss | +46.7 | ≈0 | +5.3 | cpu |
| ping/15000/16 | 4 | Loss | +70.6 | ≈0 | +18.7 | cpu |
| ping/15000/16 | 12 | Loss | +96.8 | ≈0 | +24.7 | cpu, p50 |
| ping/60000/64 | 1 | Loss | +32.1 | ≈0 | +241.4 | cpu |
| ping/60000/64 | 4 | Loss | +10.9 | ≈0 | +6.2 | cpu |
| ping/60000/64 | 12 | Loss | +21.4 | ≈0 | +21.6 | cpu |
| pipeline/600/24 | 1 | Open | +0.1 | +0.1 | +18.4 | — |
| pipeline/600/24 | 4 | Open | +0.5 | ≈0 | −0.6 | — |
| pipeline/600/24 | 12 | Open | +0.7 | ≈0 | −0.4 | — |
| relay/10000/16 | 1 | Loss | +34.9 | ≈0 | +7.9 | cpu |
| relay/10000/16 | 4 | Open | −29.6 | ≈0 | +5.5 | — |
| relay/10000/16 | 12 | Loss | −19.5 | ≈0 | +18.0 | p99 |
