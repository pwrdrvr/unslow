# Four-worker confirmations

Each entry is a paired median percentage change in cost. Negative is better.
Brackets give per-metric sign intervals with at least 95% coverage under
independent blocks. Each comparison has 12 blocks. The screen includes
p50 and both distributions. See [the protocol](../../README.md#reading-a-report)
and [the full data](comparisons.csv) for thresholds, orders and absolute costs.
Bimodal has only 64 heavy observations per process. Treat its heavy p99 as
diagnostic. Its elapsed cost includes all eight streams.

The [eight-block exploratory runs](comparisons.csv) are separate.

## AMD EPYC on Linux

### Same Rayon pool, one outer install

| Case | Reference → candidate | CPU % | Elapsed % | p99 % | Heavy p99 % | Screen |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| find-middle | rayon → session | -70.6 [-74.8, -64.9] | -68.8 [-73.6, -62.0] | -69.1 | — | win |
| hot | rayon → session | -25.0 [-41.3, -10.8] | -25.5 [-40.1, -7.4] | -38.9 | — | CPU down, open |
| short-request | rayon → session | -98.0 [-98.1, -97.9] | -93.1 [-93.2, -92.7] | -96.7 | — | win |

### Same executor, split the Rayon pool

| Case | Reference → candidate | CPU % | Elapsed % | p99 % | Heavy p99 % | Screen |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| bimodal | tokio-shared → tokio-home | -7.3 [-10.2, -4.7] | +260.0 [+244.5, +270.7] | +23.1 | +278.1 | tradeoff |
| bimodal | tokio-shared → tokio-pairs | -4.1 [-8.3, +0.1] | +91.8 [+81.3, +101.6] | -31.6 | +92.2 | tradeoff |
| bimodal | unslow-shared → unslow-home | -7.9 [-10.0, -3.5] | +256.8 [+243.7, +270.5] | -22.2 | +156.6 | loss |
| bimodal | unslow-shared → unslow-pairs | -3.7 [-11.4, -1.2] | +92.3 [+73.2, +97.3] | -52.2 | +28.7 | loss |
| chain | tokio-shared → tokio-home | -64.4 [-67.0, -61.3] | -64.4 [-66.0, -60.7] | -85.7 | — | win |
| chain | tokio-shared → tokio-pairs | -45.7 [-52.4, -33.4] | -40.2 [-53.4, -15.7] | -47.2 | — | win |
| chain | unslow-shared → unslow-home | -60.0 [-64.7, -54.2] | -58.6 [-64.5, -53.1] | -83.6 | — | win |
| chain | unslow-shared → unslow-pairs | -38.9 [-44.4, -34.0] | -36.1 [-43.1, -24.4] | -38.6 | — | win |
| find-middle | tokio-shared → tokio-home | +209.9 [+176.7, +263.2] | +277.9 [+248.4, +339.2] | +63.9 | — | loss |
| find-middle | tokio-shared → tokio-pairs | +25.0 [+18.0, +60.7] | +38.6 [+29.7, +84.7] | +42.8 | — | loss |
| find-middle | unslow-shared → unslow-home | +219.0 [+200.4, +257.6] | +315.4 [+253.9, +416.5] | +99.3 | — | loss |
| find-middle | unslow-shared → unslow-pairs | +50.9 [+19.0, +64.3] | +66.3 [+39.2, +118.4] | +68.8 | — | loss |
| hot | tokio-shared → tokio-home | -51.1 [-54.5, -47.4] | -49.8 [-51.7, -47.5] | -87.2 | — | win |
| hot | tokio-shared → tokio-pairs | -40.0 [-44.8, -35.4] | -39.1 [-45.1, -31.8] | -72.0 | — | win |
| hot | unslow-shared → unslow-home | -52.2 [-57.5, -48.3] | -52.9 [-57.2, -46.0] | -94.4 | — | CPU down, open |
| hot | unslow-shared → unslow-pairs | -45.2 [-47.8, -39.9] | -47.1 [-50.3, -41.4] | -77.0 | — | win |

### Same Rayon placement, change the executor

| Case | Reference → candidate | CPU % | Elapsed % | p99 % | Heavy p99 % | Screen |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| bimodal | tokio-home → unslow-home | +1.0 [-0.9, +2.1] | +0.7 [-1.0, +1.6] | -1.1 | +0.3 | open |
| bimodal | tokio-pairs → unslow-pairs | +0.2 [-2.1, +2.9] | +0.6 [-2.4, +3.4] | -0.7 | +0.3 | open |
| bimodal | tokio-shared → unslow-shared | +0.2 [-2.9, +4.1] | +0.6 [-2.5, +5.4] | +62.9 | +49.2 | open |
| chain | tokio-home → unslow-home | +1.3 [-2.8, +5.8] | +2.1 [-5.9, +6.0] | +8.3 | — | open |
| chain | tokio-pairs → unslow-pairs | +0.7 [-19.2, +22.3] | +1.4 [-18.2, +15.1] | +15.9 | — | open |
| chain | tokio-shared → unslow-shared | -11.0 [-14.2, -1.7] | -10.3 [-14.2, -7.8] | -3.3 | — | open |
| find-middle | tokio-home → unslow-home | +4.4 [-10.6, +24.5] | +11.8 [-3.7, +18.2] | -2.4 | — | open |
| find-middle | tokio-pairs → unslow-pairs | +14.8 [-3.8, +28.1] | +8.8 [-17.8, +31.2] | +1.2 | — | open |
| find-middle | tokio-shared → unslow-shared | +4.3 [+2.0, +10.2] | +2.3 [-15.5, +13.2] | -7.3 | — | loss |
| hot | tokio-home → unslow-home | +13.4 [+11.5, +21.3] | +11.3 [+7.6, +14.4] | +6.2 | — | loss |
| hot | tokio-pairs → unslow-pairs | +11.6 [+1.4, +19.7] | +8.4 [-8.1, +15.7] | +98.7 | — | loss |
| hot | tokio-shared → unslow-shared | +19.0 [+14.8, +26.8] | +18.3 [+3.9, +34.0] | +124.0 | — | tradeoff |

## M2 Max on macOS

### Same Rayon pool, one outer install

| Case | Reference → candidate | CPU % | Elapsed % | p99 % | Heavy p99 % | Screen |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| find-middle | rayon → session | -85.8 [-87.7, -84.6] | -86.9 [-88.1, -84.8] | -86.7 | — | win |
| hot | rayon → session | -48.5 [-55.6, -45.6] | -49.5 [-56.8, -45.9] | -27.7 | — | win |
| short-request | rayon → session | -98.3 [-98.4, -98.3] | -94.5 [-94.8, -94.2] | -97.1 | — | win |

### Same executor, split the Rayon pool

| Case | Reference → candidate | CPU % | Elapsed % | p99 % | Heavy p99 % | Screen |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| bimodal | tokio-shared → tokio-home | -2.7 [-3.7, -1.6] | +281.2 [+277.2, +286.7] | -34.6 | +227.2 | tradeoff |
| bimodal | tokio-shared → tokio-pairs | -2.3 [-3.2, -1.6] | +93.0 [+90.6, +94.7] | -24.3 | +63.0 | tradeoff |
| bimodal | unslow-shared → unslow-home | -3.4 [-4.3, -2.2] | +275.6 [+273.3, +282.0] | -58.7 | +169.4 | tradeoff |
| bimodal | unslow-shared → unslow-pairs | -3.1 [-3.5, -2.7] | +91.0 [+89.8, +92.5] | -47.3 | +39.1 | tradeoff |
| chain | tokio-shared → tokio-home | -19.8 [-31.3, +19.1] | -12.8 [-28.6, +29.2] | +53.0 | — | open |
| chain | tokio-shared → tokio-pairs | -27.8 [-33.8, +6.8] | -28.4 [-33.8, +12.4] | -43.9 | — | open |
| chain | unslow-shared → unslow-home | -12.8 [-21.1, +9.2] | -10.5 [-22.3, +22.2] | +45.2 | — | tradeoff |
| chain | unslow-shared → unslow-pairs | -4.4 [-26.5, +8.1] | -3.7 [-29.6, +10.4] | +4.0 | — | open |
| find-middle | tokio-shared → tokio-home | +254.5 [+250.5, +270.5] | +302.2 [+284.3, +335.4] | +77.9 | — | loss |
| find-middle | tokio-shared → tokio-pairs | +10.8 [+5.0, +21.0] | +17.6 [+11.7, +29.1] | +37.3 | — | loss |
| find-middle | unslow-shared → unslow-home | +175.2 [+163.5, +180.7] | +200.7 [+187.9, +210.5] | +62.0 | — | loss |
| find-middle | unslow-shared → unslow-pairs | -6.8 [-11.2, +0.4] | -4.4 [-11.2, +1.3] | +12.4 | — | open |
| hot | tokio-shared → tokio-home | -60.6 [-61.4, -56.5] | -65.2 [-67.1, -62.3] | -89.7 | — | win |
| hot | tokio-shared → tokio-pairs | -42.5 [-43.6, -40.0] | -45.5 [-50.0, -42.0] | -72.1 | — | win |
| hot | unslow-shared → unslow-home | -57.4 [-58.0, -55.7] | -66.5 [-69.8, -64.5] | -92.7 | — | win |
| hot | unslow-shared → unslow-pairs | -45.1 [-46.0, -42.5] | -48.5 [-49.7, -47.3] | -76.3 | — | win |

### Same Rayon placement, change the executor

| Case | Reference → candidate | CPU % | Elapsed % | p99 % | Heavy p99 % | Screen |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| bimodal | tokio-home → unslow-home | +0.8 [+0.0, +1.4] | +0.3 [-0.6, +0.9] | -0.3 | -0.7 | loss |
| bimodal | tokio-pairs → unslow-pairs | +0.5 [+0.2, +1.3] | +0.2 [-0.2, +1.6] | +4.5 | +1.9 | open |
| bimodal | tokio-shared → unslow-shared | +0.9 [+0.8, +2.6] | +1.2 [+0.5, +2.5] | +64.0 | +24.3 | loss |
| chain | tokio-home → unslow-home | +1.5 [-10.1, +21.2] | -3.4 [-13.5, +7.8] | +2.4 | — | open |
| chain | tokio-pairs → unslow-pairs | +14.2 [+3.7, +24.4] | +10.7 [-1.9, +27.3] | +27.1 | — | open |
| chain | tokio-shared → unslow-shared | -0.3 [-13.3, +14.0] | -0.6 [-16.4, +12.0] | -2.4 | — | open |
| find-middle | tokio-home → unslow-home | +17.9 [+16.6, +18.3] | +9.5 [+7.4, +12.6] | +15.9 | — | loss |
| find-middle | tokio-pairs → unslow-pairs | +30.5 [+21.1, +36.4] | +22.0 [+13.6, +33.3] | +3.5 | — | loss |
| find-middle | tokio-shared → unslow-shared | +53.4 [+47.2, +60.1] | +47.0 [+41.8, +56.2] | +23.4 | — | loss |
| hot | tokio-home → unslow-home | +47.4 [+32.2, +50.0] | +33.4 [+18.1, +38.7] | +36.7 | — | loss |
| hot | tokio-pairs → unslow-pairs | +29.3 [+24.9, +34.2] | +28.1 [+21.3, +36.3] | +85.4 | — | loss |
| hot | tokio-shared → unslow-shared | +36.6 [+31.2, +38.8] | +38.0 [+33.7, +46.2] | +127.8 | — | loss |
