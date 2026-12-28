# PTT-INT

This repository contains the implementation and experiments for *When Does Queue Growth Help Reconstruct the Run-Up to Congestion?* The study compares two ways to select queue reports when the same records must answer queries about the 50 ms and 10 ms before congestion.

## Reproduce the paper

Run the commands below from the repository root with Python 3.10 or later. The first command uses only the standard library and two tables of 72 pairs each.

```sh
python3 -m analysis.reproduce
```

The [144 deployments](data/deployment/pairs.csv) used the same arrival schedule within each pair. The joint score gives equal weight to the two windows. Lower mean absolute error (MAE) is better.

| Policy | 50 ms MAE (packets) | 10 ms MAE (packets) | Joint MAE (packets) | Link overhead |
|---|---:|---:|---:|---:|
| PTT-INT with immediate recovery (`prompt`) | 0.4953 | 0.0793 | 0.2873 | 0.9714% |
| Per-departure depth (`instant`) | 0.4768 | 0.1134 | 0.2951 | 0.9849% |

The relative reduction in joint MAE is 2.6% for these settings. PTT-INT has lower average error on UDP fan-in and random batches. Per-departure depth has lower error on controlled queues. The second output block uses [both policies on each recorded history](data/deployment/sharing-pairs.csv) to separate the error of window-specific settings from the extra error of sharing a setting.

### Replay packet records and render figures

The commands below work offline after installing the dependencies. They require no root privileges, P4 compiler, controller, or running switches. Each writes to a fresh directory under `build/` and prints the path.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install 'PyYAML>=6.0'
.venv/bin/python -m analysis.reproduce --replay
```

Replay joins received reports to individual departures, checks that replay of the deployed policy reproduces its reports and byte counts, and recomputes the estimates and paired intervals. Compare the resulting `summary.csv` and `sharing.csv` with [the archived results](data/deployment/). See the [data guide](data/README.md) for the other four studies, frozen settings, figure inputs, and MAWI data sources.

To regenerate the 20 experimental figures from the supplied CSVs, install Times New Roman locally and run the following commands. Figure 2 is the architecture diagram.

```sh
.venv/bin/python -m pip install 'matplotlib>=3.6'
.venv/bin/python -m analysis.plot_paper
```

### Run new experiments

Start with the [two-switch smoke test](#run-the-t1-two-switch-smoke-test). The [paired deployment procedure](#deploy-immediate-recovery-and-per-departure-depth-in-pairs) can use the supplied [frozen plans](data/immediate/) directly. New runs measure new departure times. Use replay to score the exact histories reported in the paper.

## Data plane

The reference is a P4_16/v1model program for BMv2 `simple_switch`. Each egress port maintains a Q8 one-sided EWMA of positive dequeue-queue increments. Near/far projections drive QUIET, WATCH, and BURST sampling. The predictor runs at packet-driven epochs; the committed state controls every eligible packet between epochs.

## Build and verify

Install Python dependencies in your environment:

```sh
python3 -m pip install -r requirements.txt
make build
make test
```

Building requires `p4c-bm2-ss` on `PATH`. Validation used p4c-bm2-ss 1.2.5.10, BMv2 simple_switch 1.15.0, and Python 3.12.3 on Ubuntu 24.04.

`make build` validates [config/default.yaml](config/default.yaml), generates `build/generated_params.p4`, and compiles the production entry point [p4src/ptt_int.p4](p4src/ptt_int.p4) into BMv2 JSON (`build/ptt_int.json`) and P4Info (`build/ptt_int.p4info.txtpb`). Generated files are ignored by Git. Compiler and configuration errors fail the build.

Full verification also requires `simple_switch`, `simple_switch_CLI`, `nnpy`, and BMv2's generated Python modules (`bm_runtime`, `sswitch_runtime`, and their Thrift dependency) in the test interpreter's import path:

```sh
python3 -m pip install -r requirements-test.txt
make check
```

If BMv2 installed its Python modules in a separate environment, expose that environment's `site-packages` directory with `PYTHONPATH` when running `make check`, for example:

```sh
PYTHONPATH=/path/to/bmv2/site-packages make check
```

`make check` runs unit tests and actual BMv2 packet tests. Missing tools, missing dependencies, dropped expected packets, or mismatched observations fail the tests. The BMv2 tests use private packet-in sockets, temporary directories, and dynamically chosen Thrift ports; they need no root privileges or host interface changes. Packets still traverse BMv2's real forwarding and egress queues. Processes and sockets are removed on completion.

A separate [test adapter](tests/p4/deterministic.p4) supplies precise queue and 48-bit timestamp inputs to the same production telemetry control. Tests compare every output packet and all per-port registers with an integer model. The production entry point always reads real v1model metadata.

## Run the T1 two-switch smoke test

[T1](experiments/t1.py) runs the production pipeline on two BMv2 `simple_switch_grpc` processes. P4Net 1.13.1 creates the host namespaces and links in external-controller mode. The [Go controller's p4ctl CLI](https://github.com/zhh2001/p4runtime-go-controller/tree/v2.0.1/cmd/p4ctl) installs both pipelines and the IPv4 routes in both directions. The existing Thrift helpers set switch IDs and queue parameters.

```text
t1h1 (10.0.0.1) --- 1[t1s1]2 --- 1[t1s2]2 --- t1h2 (10.0.0.2)
                                       ^ 100 packets/s
```

Use Linux with network namespace support, Python 3.10+, Go 1.26+ or automatic Go toolchain selection, `p4c-bm2-ss`, `simple_switch_grpc`, `simple_switch_CLI`, `ip`, `ping`, `ethtool`, and `tcpdump`. Run the following from the repository root as a regular user.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-t1.txt
make t1
```

The first run installs `p4ctl` v2.0.1 under `build/bin/`. Only the network test runs through `sudo`. To use another environment, pass its absolute interpreter path as `T1_PYTHON` to Make. The test uses gRPC ports 50051 and 50052 and Thrift ports 9090 and 9091.

With the default configuration, T1 checks bidirectional forwarding, verifies a two-hop UDP probe and a plain UDP probe at the receiver, then sends a train of 128 datagrams. Only port 2 of `t1s2` is rate-limited. The test requires all 130 UDP packets in the receiver capture and a BURST record at or above the queue event threshold on that port. The service rate and packet train exercise the pipeline under load.

Each run prints its own `build/t1-*/` directory containing `receiver.pcap`, `telemetry.csv`, and the two switch logs. P4Net tears down the topology on exit. The CSV contains sampled records only. `make clean` also removes these test outputs.

### Record the queue at every eligible dequeue

Run `make t1-observe` with the same prerequisites to add `queue_trace.csv` to a new T1 run. This target builds a separate pipeline under `build/observe/` with `PTT_QUEUE_TRACE` enabled. The regular `make build` and `make t1` targets leave per-packet logging disabled.

Each switch logs one observation for every forwarded, unfragmented IPv4/UDP packet processed by the telemetry control. This includes packets between predictor updates, packets skipped by the sampler, and packets that cannot fit another record. The [exporter](experiments/queue_trace.py) reads the BMv2 logs independently of the receiver capture. With the default T1 workload, each switch contributes 130 rows on port 2.

| Columns | Meaning |
|---|---|
| `switch_id`, `egress_port`, `port_seq` | Port-local dequeue order. The 32-bit counter starts at 1 on a fresh port and wraps modulo 2³². |
| `egress_ts_us`, `qdepth` | Full 48-bit switch-local egress time in microseconds and BMv2 dequeue depth in packets. |
| `normal_epoch`, `trend_q8`, `state` | The flag is 1 only when the predictor processed a normal update. The other fields give the resulting Q8 growth estimate and committed sampling state. |
| `selected`, `inserted` | Local selection after the freshness check and successful local insertion, respectively. A full hop stack can yield 1 and 0. |
| `ipv4_bytes`, `ptt_bytes` | Outgoing IPv4 length including PTT, and the PTT bytes on this transmission, including records from earlier switches. |

Use the full per-port sequence to locate threshold crossings, even when `normal_epoch` is 0. The exporter preserves log order within each switch. Switch clocks are independent. In lossless, single-path T1 runs, the port sequence matches the receiver's `packet_num` because both count the same UDP stream. The low 32 bits of `egress_ts_us` match `hop_ts_low_us` on inserted records. When comparing policies, enable the same observation mode for each run because per-packet logging adds work to BMv2.

### Measure queue reconstruction before a crossing

Run the [analysis](analysis/reconstruction.py) on the directory printed by `make t1-observe`. For example, to evaluate two window lengths in a single pass, replace `RUN_ID` with the run's suffix.

```sh
.venv/bin/python -m analysis.reconstruction build/t1-RUN_ID --window-ms 20 40 --same-us include
```

The analysis uses `queue_trace.csv` to identify events. With the default configuration, the first eligible dequeue with a depth of at least 96 packets starts an event on that switch and egress port. The next event can start only after a dequeue below 64 packets. A crossing counts even if the switch skipped the packet or the receiver has no report for it. Pass `--config` to use the thresholds and capacity from a different run configuration.

Each window includes its left endpoint and ends before the crossing packet. With `--same-us include`, earlier packets in the crossing microsecond count in dequeue order. With `--same-us exclude`, the window ends before that microsecond.

The reconstruction uses queue depths from `telemetry.csv`. The T1 reader matches a hop to a dequeue by switch ID, egress port, and packet number and checks the low 32 bits of the local timestamp. Each dequeue uses the most recent report from that port up to and including that packet. An earlier report can supply the initial estimate for a window.

The command writes two files in the run directory.

- `reconstruction_events.csv` has one row per crossing and window length. `mae_packets` is the mean absolute error over dequeues with an estimate. Dividing by the configured queue capacity gives `nmae`. A window with no estimates has a blank error. A window with no dequeues also has blank coverage.
- `reconstruction_summary.csv` has one row per window length, including runs with zero crossings. Run averages weight each event with a defined error equally. The file reports both the total and scored event counts. Coverage is the fraction of dequeues with an estimate, pooled across event windows of that length.

### Compare sampling policies on paired T1 traces

Run `make compare` with the T1 prerequisites. This creates a fresh `build/compare-*/` directory and runs eleven P4Net experiments with the instrumented PTT pipeline. Each seed starts with new switches. Only the default PTT configuration runs online. The comparison replays each policy over the same measured dequeue sequence on both switches. Replay holds queue depths and timestamps fixed, so it isolates sample placement from changes in forwarding time.

The [workload](experiments/workload.py) sets the bottleneck to 1,000 packets/s. Each seed shuffles eight trains of 288-byte IPv4 datagrams. Two slow and two fast trains target backlogs of 107 to 112 packets at offered rates of 1,300 to 1,500 and 2,800 to 3,800 packets/s, respectively. Each has a shorter counterpart at the same rate targeting 81 to 91 packets. A 260 ms gap allows the queue to drain. The train labels describe the offered load. The measured queue determines crossings.

The [replay](analysis/replay.py) checks the default policy against the received hop records and measured link bytes. It assumes lossless, ordered T1 delivery with room for two records. Each policy starts with a report on the first packet of each port and applies the configured maximum silence.

| Policy label | Sampling decision |
|---|---|
| `ptt-N-F` | Predict with near and far horizons of N and F epochs. Search ordered powers of two from 1 through 16. |
| `fixed-W-B` | Enter WATCH at W packets and BURST at B, using the same update epochs, sampling phase, recovery, and reset rules as PTT. Search threshold pairs in steps of four packets, with W ≤ B ≤ the event threshold. |
| `periodic-K` | Report every Kth packet, with K from 2 through 32. |
| `delta-D` | Check every packet. Report an absolute change of at least D packets since the last report, with D from 1 through 32. |
| `reactive` | Report every packet at or above the event threshold and use QUIET sampling below it. |
| `full` | Report on both switches for every packet. |

The primary metric is bottleneck MAE over the 50 ms before each crossing, including earlier dequeues in the same microsecond. The cost is total PTT bytes divided by original IPv4 bytes across both switch egress links over the entire run. A packet sampled only upstream costs 20 + 20 bytes, one sampled only downstream costs 20 bytes, and one sampled at both switches costs 20 + 32 bytes. Unsampled packets contribute to the denominator.

For each policy family and budget, seeds 11 through 13 select the lowest mean run MAE within the mean cost cap. Ties favor lower cost. Seeds 21 through 28 evaluate the selected settings at 50, 10, and 25 ms. Each seed has equal weight. The shorter windows reuse the primary settings. The reported test cost can differ from the tuning cap.

- `tuning.csv` and `heldout.csv` contain per-seed results. Each seed directory contains the train schedule, switch logs, packet capture, and both input CSVs.
- `comparison.csv` reports achieved cost, mean error, sample standard deviation, and slow/fast errors. A missing family under a cap means no feasible setting. Blank budgets identify the default, reactive, and full references. Differences subtract PTT from the other policy at that cap, or default PTT for the references. The 95% percentile intervals resample paired seed differences 5,000 times.
- `events.csv` separates entry into WATCH or higher from entry into BURST and records the first sample in each interval. Negative lead indicates late entry before release. A state retained from a previous event has no new lead. `error_before_elevated_sample` sums absolute errors preceding the first sample in the matched WATCH or BURST interval.
- `trains.csv` reports measured peaks, added bytes, BURST entries, and packets in BURST for each train.

To replay an existing collection and regenerate the PDF and PNG, replace `RUN_ID` with the directory suffix. Plotting requires Matplotlib and Times New Roman. The left panel shows each distinct selected configuration once, with one standard deviation across test seeds. The right panel shows seed means and their average at the 1% tuning cap.

```sh
.venv/bin/python -m analysis.compare build/compare-RUN_ID
python3 -m analysis.plot_comparison build/compare-RUN_ID
```

### Evaluate state-dependent change thresholds

The optional [change sampler](config/change.yaml) uses the same predictor and state machine. On every eligible dequeue, it compares the current depth with the depth in the last successful local report. The initial setting reports increases of at least 3, 2, or 1 packet in QUIET, WATCH, or BURST, respectively. A decrease of at least 8 packets triggers a report in any state. Omit `fall_packets` to apply the state-dependent limit in both directions. The first report and maximum silence rule still apply.

The sampler adds one 20-bit register per port. Zero means no successful insertion yet. A successful insertion stores the reported depth plus one. A full hop stack leaves the previous depth and timestamp intact. The default configuration omits the `change` section and keeps the original eight registers and sampling masks.

Use the T1 environment and replace each run suffix with the one printed by the preceding command.

```sh
make ablate
.venv/bin/python -m experiments.confirm build/ablation-RUN_ID
python3 -m analysis.plot_ablation build/confirm-RUN_ID
```

`make ablate` deploys the experimental configuration on both switches, tunes on seeds 31 through 33, and evaluates the frozen settings on seeds 41 through 48. Run `.venv/bin/python -m analysis.compare build/ablation-RUN_ID` to repeat the analysis on the same traces. The search adds the following families to the original comparison.

| Symmetric | Fixed decrease of 8 packets | Rule |
|---|---|---|
| `adaptive` | `asym` | Predictive state selects a change limit of Q, 2, or 1 packet. |
| `level` | `levelasym` | Static WATCH and BURST depth thresholds select the same limits at the same update epochs. |
| `binary` | `binaryasym` | Keep Q through WATCH and tighten to 1 at BURST. |
| `early` | `earlyasym` | Tighten to 1 at WATCH and retain it in BURST. |
| `delta` | `directional` | Use a constant threshold without a state machine. The directional variant searches rise limits from 1 through 8 packets. |

Q ranges over 3, 4, 6, and 8 packets. State-based labels list the two horizons or depth thresholds, then the QUIET and WATCH limits and any fixed decrease limit. The budget sweep includes steps of 0.02 percentage points between 0.8% and 1%. Each family tunes independently. In `comparison.csv`, `diff_vs_ptt` subtracts the MAE of the policy in `reference`, which is the selected `asym` configuration for each budget. In `matched.csv`, variants of the 1% selection keep the remaining parameters fixed without retuning. Their achieved costs can differ.

The [confirmation run](experiments/confirm.py) compiles and deploys the 1% asymmetric selection for the 50 ms objective. It checks the online sampler against the receiver records and link bytes on seeds 51 through 58. All other settings are replayed on these same traces using the previous budget selections. The plot uses the 1% selections and writes `ablation.pdf` and `ablation.png`.

Test results include `all_mae` over all bottleneck dequeues and `falling_mae` over dequeues with lower depth than the immediately preceding dequeue. The `noncrossing_bytes` field counts added bytes on both links for trains whose measured peak stays below the event threshold. Summary rows average these values across seeds.

### Test transfer to changing traffic

Use an ablation directory from `make ablate` as the source of the frozen settings. The [traffic generator](experiments/stress.py) compiles its 1% asymmetric selection and runs both switches with that policy. The [analysis](analysis/stress.py) uses the saved selections in `transfer.csv` and the measured traces. Run the following from the repository root with the T1 and plotting prerequisites.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.stress build/ablation-RUN_ID
.venv/bin/python -m analysis.stress build/stress-RUN_ID
python3 -m analysis.plot_stress build/stress-RUN_ID
```

Each seed uses six episodes with four targets of 105 to 110 packets and two targets of 86 to 89 packets in random order. Two UDP flows share the T1 path. One sends evenly spaced packets within each active phase. The other distributes a fixed packet count at random times within each phase, including the 260 ms between episodes. Its nominal rate ranges from 200 to 400 packets/s. The three workloads share episode targets, background rates, and initial buildup durations for a given seed.

| Workload | Intended queue trajectory at 1,000 packets/s |
|---|---|
| Background | Rise directly to the target over 60, 90, 150, 210, or 270 ms. |
| Reversal | Reach 86 packets, drain 12 over 24 ms, then climb to the target. |
| Oscillation | Reach 74 packets, repeat an 8-packet rise and a 6-packet drop three times, then climb to the target. |

Measured dequeue depths determine events. Each workload uses separate switches for each run. Seeds 61 through 63 tune each workload independently. Seeds 71 through 78 evaluate every comparison on paired traces at 50, 10, and 25 ms. Replay checks the deployed configuration against captured reports and measured bytes.

The analysis compares predictive, static-depth, and constant change thresholds, each with symmetric and asymmetric limits. The root `comparison.csv` separates the following comparisons by `regime`.

- `transfer` reuses the source selections at the 0.82% and 1% tuning caps. Their achieved costs can change on new workloads.
- `calibrated` sets a common cap to the deployed policy's mean overhead on the new tuning seeds. Each family independently minimizes pre-crossing MAE under that cap.
- `one_percent` repeats the selection with a 1% cap on each workload.
- `cost_band` holds the deployed rise and fall limits fixed and selects the most accurate static triggers within 0.01 percentage points of the deployed tuning cost. Here `budget_pct` is the center of the band. If the band contains no candidate, this comparison is omitted.
- `fall_only` compares the deployed policy with its symmetric counterpart at identical horizons and rise limits.

Each workload directory contains per-seed scores, events, and episode summaries. In `events.csv`, `max_drawdown` measures the largest drop from a previous high within the window. `below_peak_points` and `below_peak_error_sum` count dequeues and accumulate absolute error while depth stays below the running high, including partial recovery. The plot shows static depth minus predictive sampling for both pre-crossing MAE and link overhead. It shows the 0.82% source selections, the calibrated selections, and the cost-band comparison. Open symbols denote paired seeds and filled symbols denote means. Horizontal lines in the error panel give paired 95% bootstrap intervals.

### Preserve detail during high-depth reversals

The change sampler accepts `low_fall_packets` in place of `fall_packets`. On a decrease from the last successful report, it uses the current state's rise limit when the current depth is at or above the queue release threshold. Below that depth it uses `low_fall_packets`. For example, with a release threshold of 64, a BURST decrease to 64 packets uses a limit of 1, while a decrease to 63 uses the configured low-depth limit. This check runs on each eligible dequeue without adding a register, a packet field, or a state transition.

The [experiment](experiments/recovery.py) reads only the configuration and tuning runs from a T1 stress directory. It selects one configuration per family and budget across background, reversal, and oscillation traffic. The predictive (`gated`) and static-depth (`levelgated`) families both use a low-depth fall limit of 8 packets. Their labels list the two horizons or state thresholds, the QUIET and WATCH rise limits, and the low-depth fall limit. The search also includes the six families from the stress comparison.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.recovery build/stress-RUN_ID
.venv/bin/python -m analysis.recovery build/recovery-RUN_ID
python3 -m analysis.plot_recovery build/recovery-RUN_ID
```

For each seed the analysis gives the three workload MAEs equal weight and computes the ratio of summed extra bytes to summed original bytes. Tuning uses seeds 61 through 63 at caps from 0.6% through 1.2% in steps of 0.1 percentage points. The experiment saves the choices in `selection.csv` before compiling the 1% predictive selection and collecting new traces on seeds 81 through 88.

The [analysis](analysis/recovery.py) verifies the deployed configuration against the receiver records and link cost, then compares the frozen policies on paired traces. The primary window is 50 ms. The 10 and 25 ms windows reuse the same settings. In `comparison.csv`, the `pooled` rows resample whole seed groups, preserving the three workloads within each group. `matched.csv` holds the 1% predictive and static selections' state triggers and rise limits fixed while varying only the fall rule. The plot shows pooled error and achieved cost across budgets, plus the paired static-minus-predictive differences at the 1% tuning cap.

### Transfer frozen policies across service rates and traffic mixes

The [transfer experiment](experiments/transfer.py) copies `config.yaml` and `selection.csv` from a recovery run. It deploys the frozen 1% predictive configuration at 500, 1,000, and 2,000 packets/s. The predictor epoch remains 5 ms. The state triggers and change limits stay fixed across all rates and mixes.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.transfer build/recovery-RUN_ID
.venv/bin/python -m analysis.transfer build/transfer-RUN_ID
python3 -m analysis.plot_transfer build/transfer-RUN_ID
```

Each seed from 91 through 98 runs all nine rate and mix combinations in randomized order. Each run contains six episodes targeting 105 to 110 packets and one shorter episode of each shape targeting 86 to 89 packets. The table counts only the six high targets.

| Mix | Direct growth | Reversal | Oscillation |
|---|---:|---:|---:|
| Balanced | 2 | 2 | 2 |
| Growth | 4 | 1 | 1 |
| Turns | 0 | 3 | 3 |

Within a seed and mix, the sender multiplies all packet times and gaps by 1,000 divided by the service rate. This preserves packet counts, the order of both flows, and offered load relative to service. The measured queue determines which episodes cross. If the receiver capture times out, the collector keeps that attempt in a separate `failed-test-*` directory and retries the same schedule once.

The [analysis](analysis/transfer.py) replays all families selected under the original 1% cap. It also compares the predictive and static depth-dependent policies from the other source budgets. Each rate has per-mix and pooled results. The pooled MAE weights the three mixes equally within each seed. Pooled cost uses total added bytes divided by total original bytes across the mixes. Paired bootstrap intervals resample complete seeds at a given rate.

- `comparison.csv` reports achieved cost and error. The primary 50 ms window and 10 and 25 ms sensitivity windows keep their original definitions.
- `scaled.csv` selects 100, 50, and 25 ms at 500, 1,000, and 2,000 packets/s, respectively. These windows cover the nominal service time of 50 packets. `exposure.csv` records the actual dequeue count in each window and the run's median spacing between consecutive dequeues with positive queue depth.
- `transfer.pdf` and `transfer.png` compare both window definitions and link overhead at the original 1% cap. `tradeoff.pdf` and `tradeoff.png` show the frozen budget sweep at each rate.

### Scale the update interval at the bottleneck

The [epoch experiment](experiments/epochs.py) sets the minimum interval between updates to the nominal service time of five packets. The optional `port_epoch` section selects one switch and egress port at compile time. For example, the 500 packets/s configuration adds the following fields.

```yaml
port_epoch:
  switch_id: 2
  egress_port: 2
  epoch_us: 10000
```

The same section accepts an optional pair of `near_horizon` and `far_horizon` values in local epochs. Both must be powers of two with `1 <= near_horizon < far_horizon <= 256`. The override applies to state transitions and the far projection in each transmitted record. Other ports retain the global predictor settings.

At 500, 1,000, and 2,000 packets/s, the bottleneck uses 10, 5, and 2.5 ms, respectively. A gap longer than four local intervals clears the trend. The upstream switch keeps its 5 ms interval. Idle reset and maximum silence remain at 100 ms. The predictive and static triggers share the same update schedule.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.epochs build/transfer-RUN_ID
.venv/bin/python -m analysis.epochs build/transfer-RUN_ID build/epochs-RUN_ID
python3 -m analysis.plot_epochs build/epochs-RUN_ID
```

The [analysis](analysis/epochs.py) pairs both intervals on each measured trace and reuses the depth-dependent policies selected at all seven source budgets. The transfer set contains the three original mixes on seeds 91 through 98. The confirmation set uses balanced traffic on seeds 101 through 108 with the scaled 1% predictive configuration deployed. Each set checks the deployed sampler against the received records and measured link bytes. The two sets have separate estimates.

- `comparison.csv` reports achieved cost and static minus predictive MAE at each interval. The primary window remains 50 ms. The 10 and 25 ms windows and the service time of 50 packets use the same frozen settings.
- `effects.csv` gives fixed minus scaled MAE and overhead in percentage points for each distinct policy. Positive differences indicate lower error or cost with scaling. Both comparisons resample paired seeds for the MAE intervals.
- `heldout.csv` contains per-seed results. Each rate directory includes `events.csv` and `trains.csv` for the two 1% selections. In `segments.csv`, the absolute errors from the first and last 25 ms each use the full event's covered point count as the denominator. The two contributions sum to the 50 ms MAE.
- The [plots](analysis/plot_epochs.py) show the two intervals at the 1% tuning cap (`epochs`) and the cost and error of all frozen selections with scaled intervals (`scaled-cost`). Both use the primary window and export PDF and PNG files.

### Separate the near and far horizons at 2,000 packets/s

The [horizon experiment](experiments/horizons.py) keeps the bottleneck update interval at 2.5 ms. It pairs near horizons of 4 and 8 epochs with far horizons of 16 and 32 epochs. The nominal projection spans are 10 or 20 ms for BURST and 40 or 80 ms for WATCH. The primary configuration extends only the far horizon. The upstream switch retains its 5 ms interval and 4/16 horizons. All variants reuse the change thresholds selected under the original 1% tuning cap.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.horizons build/transfer-RUN_ID
.venv/bin/python -m analysis.horizons build/transfer-RUN_ID build/horizons-RUN_ID
python3 -m analysis.plot_horizons build/horizons-RUN_ID
```

The [analysis](analysis/horizons.py) separates transfer seeds 91 through 98 from confirmation seeds 111 through 118. Each seed covers all three mixes. The transfer traces use the original 5 ms predictor online. The confirmation runs deploy the far-only extension. Both sets replay all four horizon pairs, the original 5 ms predictor, and static depth triggers at both intervals. Online replay checks the received records and link bytes.

- `variants.csv` maps each mode to its base policy and local timing. `heldout.csv` gives per-seed results. In `comparison.csv`, positive `diff_vs_primary` values indicate higher MAE than the far-only configuration. The paired intervals resample complete seeds.
- `events.csv` separates state transitions from actual reports. `lead-shifts.csv` subtracts original lead times from far-only lead times at the same crossing. The elevated state includes WATCH and BURST. `trains.csv` includes BURST activity and bytes on trains that never cross.
- `segments.csv` separates the first and last 25 ms of the primary window. Each part retains the full 50 ms denominator. `segment-means.csv` averages events within a run and weights the three mixes equally per seed.
- The [plots](analysis/plot_horizons.py) export the seven configurations (`horizons`) and the lead-time and error differences (`mechanism`) in PDF and PNG.

### Tune shared and rate-specific samplers under byte caps

The [budget experiment](experiments/budgets.py) compares the predictive and static depth triggers at 500, 1,000, and 2,000 packets/s. Both use a minimum update interval equal to the nominal service time of five packets. The near horizon keeps its base epoch count. The far horizon keeps at least its nominal duration at 1,000 packets/s, so its epoch count doubles at 2,000 packets/s. The upstream switch uses 5 ms updates and the base horizons.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.budgets --workers 4
.venv/bin/python -m analysis.budgets build/budgets-RUN_ID
python3 -m analysis.plot_budgets build/budgets-RUN_ID
```

The experiment collects all nine combinations of rate and traffic mix for each tuning seed (121 through 123) with the observation build of `config/change.yaml`. The [analysis](analysis/budgets.py) evaluates 40 predictive and 1,200 static settings on the same dequeues. Both families use QUIET limits of 3, 4, 6, or 8 packets, a WATCH limit of 2, a BURST limit of 1, and an 8-packet fall limit below the release depth. Predictive settings use ordered powers of two from 1 through 16. Static WATCH and BURST thresholds range from 4 to 96 packets in steps of 4, with WATCH at or below BURST.

At each cap from 0.6% through 1.2% in steps of 0.1 percentage points, each family minimizes mean pre-crossing MAE over 50 ms. Shared settings must meet the mean tuning cap at every rate. Rate-specific settings minimize the same objective separately at each rate. Within each seed and rate, MAE weights all three mixes equally and cost uses the ratio of summed extra bytes to summed original bytes. Shared selection weights rates equally. Ties favor lower peak mean overhead across the relevant rates, then policy order.

The experiment saves `selection.csv` before deploying the shared 1% predictive selection on seeds 131 through 138. Each rate has its own compiled configuration. All selected policies replay on the test traces, with receiver and link-byte checks for the deployed sampler. The 10 and 25 ms windows and the nominal service time of 50 packets reuse the 50 ms selections.

- `tuning.csv` reports candidate scores. An empty policy in `selection.csv` indicates that no candidate met the cap. Test overhead is measured independently.
- `comparison.csv` reports static minus predictive MAE and paired 95% bootstrap intervals. The `all` rows keep all nine rate and mix combinations together for each resampled seed. A rate-specific result spans all rates only when each rate has a feasible selection.
- `sharing.csv` reports shared minus rate-specific error and cost for each family at each rate and across all rates. `heldout.csv` contains per-seed scores across the three mixes. Each rate directory includes `events.csv` and `trains.csv` for the shared 1% comparison.
- The [plots](analysis/plot_budgets.py) export the 1% comparison (`primary`), paired differences (`budget-effects`), and measured error and cost curves (`shared` and `per_rate`) in PDF and PNG.

### Compare with rate-aware queue-depth triggers

The [rate-aware control experiment](experiments/rate_control.py) gives a depth-based trigger the same configured service rate as the predictor. It preserves the update schedule, change limits, and 96-packet event threshold of the budget experiment. The upstream switch retains the base depth thresholds.

For each base threshold `q` at 1,000 packets/s, let `s` be the bottleneck rate divided by 1,000 packets/s. WATCH and BURST independently select one of three rules.

| Rule | Local threshold | Quantity held fixed before clipping |
| --- | --- | --- |
| `depth` | `q` | Queue depth |
| `delay` | `s * q` | Nominal service time of the queued packets |
| `margin` | `96 - s * (96 - q)` | Nominal service time of the gap to the event threshold |

The analysis clips each threshold to 1 through 96 packets and rejects settings with WATCH above BURST at any rate. Equal thresholds are allowed. The resulting 6,408 candidates include all 1,200 fixed-depth settings. The margin expresses a depth gap in service units.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.rate_control build/budgets-RUN_ID --workers 4
.venv/bin/python -m analysis.rate_control build/budgets-RUN_ID build/rate-control-RUN_ID
python3 -m analysis.plot_rate_control build/rate-control-RUN_ID
```

The [analysis](analysis/rate_control.py) reuses the tuning traces and fixed-depth scores from seeds 121 through 123. A cached score requires identical bottleneck settings and equivalent upstream decisions. Thresholds above the largest observed upstream depth are unreachable. Selection minimizes mean 50 ms MAE across rates and mixes under two constraints.

- The primary comparison (`shared`) applies each nominal budget cap separately at every rate. It keeps the original predictor and fixed-depth selections.
- The sensitivity analysis (`predictive_cost`) limits the rate-aware control to the predictor's achieved mean tuning overhead at each rate. Both comparisons report the actual test overhead.

`baseline.csv` preserves the earlier selections. `selection.csv` records each selected rule pair, the local thresholds, and the tuning ceilings. Policy labels list the base WATCH and BURST depths, QUIET and WATCH rise limits, low-depth fall limit, and the two rules in WATCH/BURST order.

The `replay` directory reports the prior test seeds 131 through 138. The `confirmation` directory reports new seeds 141 through 148. Each covers all nine rate and mix combinations per seed. The shared 1% predictive configuration runs online. The depth controls replay on the same queue traces. Each directory includes `comparison.csv` (control minus predictive MAE), `control-gain.csv` (fixed minus rate-aware MAE and overhead under the nominal cap), and `heldout.csv` (per-seed results). The rate directories contain per-event and per-train data for both 1% comparisons. The [plots](analysis/plot_rate_control.py) export the 1% comparison, paired error differences across budgets, and differences in error and overhead by workload mix as PDF and PNG.

### Match expected costs and vary the queue shape

The [shape experiment](experiments/shapes.py) varies the final growth rate independently of the preceding reversals. It uses the two completed experiments above for selection and the same three bottleneck rates.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.shapes build/budgets-RUN_ID build/rate-control-RUN_ID
.venv/bin/python -m analysis.shapes build/shapes-RUN_ID --previous build/budgets-RUN_ID build/rate-control-RUN_ID
python3 -m analysis.plot_shapes build/shapes-RUN_ID
```

Each of eight test seeds (151 through 158) produces one run per rate. A run shuffles 27 episodes. Each of the nine shapes has two high targets (106, 108, or 110 packets) and one low target (86 or 88). A seed pairs the targets, packet order, and relative arrival times across rates. Actual dequeues determine crossings.

1. Build a nominal 72-packet backlog over 144 service intervals.
2. Hold the offered load at the service rate, drain and refill 12 packets once, or drain and refill 4 packets three times. Each pattern lasts 48 intervals. The two reversal patterns have the same total drawdown and different excursion depths.
3. Add a net 0.5, 1, or 2 packets per service interval until the target. Leave 260 intervals of background traffic before the next episode.

The [selection code](analysis/frontier.py) saves the following comparisons before the test runs. A randomized plan selects one configuration for an entire run. The [analysis](analysis/shapes.py) replays each endpoint on the full trace and averages outcomes using the selection probabilities. Expected cost can differ from an individual run's cost.

- `shared` keeps the cross-rate 1% selections. The shared predictor runs online and its reports and link bytes are checked against replay.
- `matched` uses each family's lower convex envelope of mean 50 ms MAE versus overhead on the original tuning seeds at each rate. Neighboring vertices bracket 0.8%, 0.9%, and 1% expected overhead. The 1% target is primary. The optional `--previous` argument also evaluates both comparisons on the two earlier mixed workloads and supplies the inputs to the transfer plot.

A separate sensitivity analysis (`calibrated`) uses only link costs from seeds 161 through 163. At each rate, it takes the midpoint of the overlap between the two families' cost ranges on these seeds. Each family interpolates between the neighboring costs of its original matched endpoints. The target varies by rate and appears in `calibration.csv`. The two earlier comparisons keep their original weights.

- `frontier.csv` and `plans.csv` record tuning vertices and frozen probabilities. Each rate directory under `shapes` contains per-policy results, train and event records, and observed queue shapes. Cumulative departures plus queue depth estimate phase boundaries. Observed final growth measures depth change per departure from the start of the final phase through the first crossing.
- `shapes/comparison.csv` reports full runs. `shapes/cells.csv` breaks down results by offered growth and reversal count. Cell costs include all episodes of that shape. MAE averages crossings within a run. Rates receive equal weight within a seed. Differences subtract predictive results from depth-based results. The 95% bootstrap intervals resample complete seed pairs 5,000 times with configuration probabilities held fixed.
- `shapes/contrasts.csv` measures changes in the paired gap as one factor varies, averaging over the other factor. The [plots](analysis/plot_shapes.py) show the transfer comparison, sensitivity to the 10, 25, and 50 ms windows, and both sets of shape-specific gaps in PDF and PNG.

### Keep WATCH precision at high queue depths

The [floor experiment](experiments/floor.py) enables `change.watch_at_release: true` alongside `low_fall_packets`. On every eligible dequeue at or above the release threshold, QUIET uses the WATCH change limit for both rises and falls. With the experiment's two-packet WATCH limit and successful delivery of every selected record, the most recently reported depth differs from the current depth by at most one packet in this region. BURST still reports every change. The rule leaves the state, recovery count, packet format, and register layout unchanged. Omitting the flag preserves the original sampler.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.floor build/shapes-RUN_ID --workers 9
.venv/bin/python -m analysis.floor_results build/floor-RUN_ID --previous build/budgets-RUN_ID build/rate-control-RUN_ID
python3 -m analysis.plot_floor build/floor-RUN_ID
```

[Selection](analysis/floor.py) uses the nine controlled runs with seeds 161 through 163 for both MAE and cost. At each rate, both the original and modified predictors have 40 candidates. Both rate-aware depth controls have 6,408 candidates. The experiment freezes the following whole-run probabilities in `plans.csv` before collecting new test data.

- `cap-0.8`, `cap-0.9`, and `cap-1.0` minimize expected 50 ms MAE on each family's lower convex envelope subject to the indicated percentage cap. A family can leave budget unused when its lowest-error point costs less than the cap. The 1% cap is primary.
- `common` uses the largest cost on all four efficient frontiers at each rate. The 0.8% cap also yields an exact four-way tuning cost match on these traces.
- The [analysis](analysis/floor_results.py) adds a `toggle` comparison. It turns off the floor while retaining each enhanced sampler's parameters and probabilities from the 1% plan.

Seeds 171 through 178 use all nine queue shapes in each run. The modified predictor runs online at the lower endpoint of its 1% plan, which has a single endpoint at each rate in this experiment. Replay checks its receiver records and link bytes. Other results are expectations over full-run replays. The optional `--previous` paths evaluate transfer to the earlier mixed workloads and supply the transfer plot. Test costs can differ from tuning costs.

Each dataset contains per-seed scores in `seeds.csv`, means in `means.csv`, and first-minus-second differences with 95% paired bootstrap intervals in `differences.csv`. The analysis resamples complete seeds 5,000 times and weights rates equally within a seed. The time contributions (`first25`, `next15`, `last10`) and depth contributions (`low`, `high`) each sum to 50 ms MAE using the full window denominator. The 10 and 25 ms MAEs use their own denominators. Each rate directory contains per-configuration results, with event and episode details for the confirmation runs. The [plots](analysis/plot_floor.py) export the rate comparison, time contributions, and mixed workload transfer as PDF and PNG.

### Transfer frozen samplers across queue trajectories

The [matched workload](experiments/generalization.py) copies the sampling floor experiment's `plans.csv` and rebuilds each pipeline from its frozen configuration. Each of eight fresh seeds (181 through 188) runs at 500, 1,000, and 2,000 packets/s. Each run interleaves four patterns in random order without resetting sampler state between episodes.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.generalization build/floor-RUN_ID
.venv/bin/python -m analysis.generalization build/generalization-RUN_ID
python3 -m analysis.plot_generalization build/generalization-RUN_ID
```

Each pattern has four high targets (104 or 108 packets) and two low targets (88 packets). For a given target slot, all patterns share the same packet count, duration, and background arrivals. Three patterns grow by one packet per service interval, hold at 48, 72, or 84 packets for 48 intervals, then resume growth. The continuous rise spreads the same foreground traffic evenly over the entire buildup. Each episode ends with 260 intervals of background traffic. The per-rate `observed.csv` reports measured peaks and median depths during each scheduled hold. The cumulative arrivals at each dequeue identify the hold boundaries.

The [analysis](analysis/generalization.py) keeps every configuration and whole-run probability fixed. The predictive sampler with the floor runs online under the 1% tuning plan. Replay checks its records and byte counts and estimates the other plans on the same traces. Overhead includes both links and every episode, including those below 96 packets. The 1% cap and common cost apply to tuning data. Test costs appear alongside reconstruction errors.

- `seeds.csv` and `means.csv` give per-pattern results for the primary 50 ms window and the 10 and 25 ms windows. The pooled estimates weight service rates equally within each seed.
- `summary.csv` reports the equal-weight mean over patterns, the largest pattern mean at 50 ms, the corresponding pattern, and link overhead.
- `shifts.csv` subtracts the 72-packet hold MAE from each other pattern's MAE. `differences.csv` subtracts the predictive sampler with the floor from each alternative. Both use 5,000 paired bootstrap draws of complete seeds for 95% intervals. Each draw determines the worst pattern separately for each sampler.
- The [plots](analysis/plot_generalization.py) show per-pattern error and overhead, mean and worst error by rate, and changes relative to the 72-packet hold. Each figure is available as PDF and PNG.

### Match link overhead on independent queue trajectories

The [calibration experiment](experiments/calibration.py) takes the previous trajectory directory as input. It copies the original configurations and plan endpoints and generates fresh traffic with the same four patterns. Seeds 191 through 193 supply nine calibration runs. Seeds 201 through 208 supply 24 test runs.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.calibration build/generalization-RUN_ID
.venv/bin/python -m analysis.calibration build/calibration-RUN_ID
python3 -m analysis.plot_calibration build/calibration-RUN_ID
```

At each service rate, the [calibration code](analysis/calibration.py) measures both links' added bytes for every distinct configuration in `plans.csv`. It averages overhead across calibration seeds without evaluating reconstruction. The four families share a feasible interval from the largest minimum cost to the smallest maximum cost. The primary target is 1% at every rate. The lower and upper limits are secondary targets specific to each rate.

The experiment saves endpoint costs in `calibration-costs.csv` and freezes whole-run probabilities in `frozen.csv` before testing. For each family, a target between two adjacent costs selects the higher-cost configuration with probability equal to the fraction of the interval below the target. An exact match uses a single configuration. Targets outside the shared interval stop calibration.

The previous 1% cap configuration with the predictive sampling floor runs online throughout. Replay checks its receiver records and link bytes. Test results are expectations over full-run replays with the frozen probabilities. The analysis retains the original `cap-1.0` plans alongside `matched`, `low`, and `high` on these same test traces. Matching the expected overhead for an entire calibration run allows individual patterns and test runs to differ in cost.

The analysis uses the same event windows, equal pattern weights, and paired bootstrap as the preceding experiment. Both `differences.csv` (50 ms MAE in packets) and `cost_gaps.csv` (percentage points) subtract the second family from the first. Each depth trigger is paired with the predictor using the same floor setting. A third comparison subtracts the predictor with the floor from the original predictor. Worst MAE compares each family's largest pattern mean. The [plots](analysis/plot_calibration.py) show the paired gaps by pattern, results by service rate, and sensitivity to the calibration target.

### Transfer the calibrated samplers to concurrent UDP flows

The [fan-in experiment](experiments/fanin.py) takes the completed calibration directory above. One T1 sender uses nine UDP source sockets to reach one receiver. Eight foreground flows share a bottleneck with a background flow. Packet lengths, the topology, and the online sampler stay fixed.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.fanin build/calibration-RUN_ID
.venv/bin/python -m analysis.fanin build/fanin-RUN_ID
python3 -m analysis.plot_fanin build/fanin-RUN_ID
```

Each run randomly interleaves six episodes of each start pattern. Four slots carry 188 or 192 foreground packets and two carry 168. Within each slot, the patterns share per-flow packet counts, relative timing jitter, and background arrivals. The first packet of each foreground flow is scheduled at its start. Each subsequent packet falls at a random time within its own pacing interval.

| Start pattern | Foreground schedule in service intervals |
|---|---|
| Together | All eight flows start at zero and send over 112 intervals. |
| Staggered | Starts are evenly spaced from 0 to 40. Each flow sends over 72 intervals. |
| Two waves | Four flows start at 0 and four at 68. Each wave carries half the foreground packets over 44 intervals. |

The background flow sends one packet at a random time in each block of four intervals throughout the 112 active intervals and the following 260 drain intervals. A seed preserves the packet sequence across rates. Actual bottleneck dequeues determine crossings.

The primary comparison (`transfer`) keeps the previous 1% calibration probabilities in `transfer.csv`. The secondary comparison (`local`) uses only overhead measurements from nine new runs with seeds 211 through 213. At each rate it matches the target closest to 1% within the four families' common cost interval. The experiment freezes these probabilities in `frozen.csv` before collecting the 24 test runs with seeds 221 through 228.

The [analysis](analysis/fanin.py) evaluates both sets of whole-run probabilities on the same test traces, weighting the three patterns and rates equally. It reports mean and worst-pattern 50 ms MAE, 10 and 25 ms MAE, and achieved overhead. In `contributions.csv`, the three time segments share the full 50 ms denominator. Their paired differences sum to the corresponding MAE difference in `differences.csv`. Intervals use 5,000 paired bootstrap draws of complete test seeds. The [plots](analysis/plot_fanin.py) show paired gaps, results by rate, and the timing of the gains.

### Retune both triggers for UDP fan-in

The [retuning experiment](experiments/retune.py) takes the completed fan-in directory. It reuses only the nine calibration traces from seeds 211 through 213 for selection. Both link overhead and reconstruction error now guide the search. Each service rate has separate choices for all four families. With and without the high-depth floor, the search considers 40 predictive and 6,408 rate-aware depth configurations per rate.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.retune build/fanin-RUN_ID --workers 9
.venv/bin/python -m analysis.retune build/retune-RUN_ID
python3 -m analysis.plot_retune build/retune-RUN_ID
```

The [selection code](analysis/retune.py) averages per-run 50 ms MAE and overhead across tuning seeds. It saves all candidate scores in `tuning.csv` and the selected configurations and whole-run probabilities in `plans.csv`. Each family has its own lower convex envelope of MAE versus overhead.

| Plan | Selection at each service rate |
|---|---|
| `matched` | Interpolate adjacent vertices at the common efficient cost closest to 1%. This is the primary comparison. |
| `single` | Minimize MAE over all individual candidates within the same cap. A candidate above a segment of the envelope can win. |
| `prior-budget` | Interpolate the new envelopes at the previous fan-in calibration target. |
| `cost-only` | Keep the previous calibration probabilities from `cost-only.csv` at that same target. |

Seeds 231 through 238 provide 24 fresh test runs. Each rate deploys the original predictor's `single` selection. Replay checks the receiver records and link bytes for that configuration, then evaluates all plans on the same traces. Mixtures report expectations over entire runs. The test overhead can differ from the tuning target.

The analysis preserves the preceding experiment's pattern weights, window definitions, paired intervals, and time decomposition. In `retuning.csv`, positive differences indicate a reduction in MAE or overhead from `cost-only` to `prior-budget`. The [plots](analysis/plot_retune.py) compare the primary and single-configuration results, then show the effect of retuning at the previous target.

### Test transfer in both directions

The [bidirectional analysis](analysis/bidirectional.py) replays 48 existing test traces. It uses the completed trajectory calibration and fan-in retuning directories as read-only inputs. Each output subdirectory names the **target** workload.

```sh
.venv/bin/python -m analysis.bidirectional build/calibration-RUN_ID build/retune-RUN_ID --workers 9
python3 -m analysis.plot_bidirectional build/bidirectional-RUN_ID
```

| Target | Patterns | Tuning seeds | Test seeds |
|---|---|---|---|
| `holds` | Continuous rise and three hold depths | 191 through 193 | 201 through 208 |
| `fanin` | Together, staggered, and two waves | 211 through 213 | 231 through 238 |

The search scores the full grid on the nine controlled tuning runs and reuses the corresponding fan-in grid from `tuning.csv`. Each family and rate has its own lower convex envelope of 50 ms MAE versus link overhead. Both directions use three plans.

- `transfer` takes the source envelope at 1% and preserves the configurations and whole-run probabilities.
- `calibrated` takes all source vertices, sorts them by overhead on the target tuning traces, and mixes adjacent costs. Only byte counts guide this reweighting.
- `local` selects from the full target envelope using target tuning error and overhead. The last two plans share the feasible cost closest to 1% across all four families at each rate.

Both sets of probabilities in `plans.csv` are frozen before replay. The analysis reports achieved test overhead, equal-weight mean MAE, and worst-pattern MAE in `summary.csv`. A change in overhead can affect direct transfer error.

In `penalties.csv`, a row with an empty `second` field subtracts the same family's local result from its transferred or calibrated result. Rows with two families subtract the predictive penalty from the depth penalty under the same floor setting. Positive MAE differences in these rows indicate a smaller transfer penalty for prediction. The 95% intervals use 5,000 paired bootstrap draws over eight complete test seeds per target. Each draw preserves all service rates and patterns and reselects the worst pattern for each plan and family. The [plots](analysis/plot_bidirectional.py) show absolute performance, direct transfer penalties, and penalties after cost calibration.

### Transfer to randomly timed UDP batches

The [batch experiment](experiments/batches.py) takes the completed bidirectional analysis directory. It averages the two source workloads' tuning MAE and overhead for each candidate at each rate. It freezes the resulting 1% mixtures and single configurations in `source/plans.csv` before collecting batched traffic. The original predictor's single configuration runs online.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.batches build/bidirectional-RUN_ID --workers 9
.venv/bin/python -m analysis.batches build/batches-RUN_ID
python3 -m analysis.plot_bidirectional build/batches-RUN_ID --batches
```

Each episode has eight foreground UDP flows and one background flow. Each foreground flow divides 112 service intervals among batches in proportion to their packet counts. Each batch starts at an independent uniform time within its interval and sends its packets back to back. The maximum batch size is 2, 4, or 8 packets. The last batch carries the remaining packets.

Each run interleaves six episodes per batch size. The four high slots have 188 or 192 foreground packets and the two low slots have 160. For each slot, all three batch sizes share per-flow packet counts and background arrivals. The background flow sends one packet at a random time in every four service intervals throughout the active period and 260 drain intervals. Actual dequeues determine threshold crossings.

The [selection and analysis code](analysis/batches.py) uses nine target tuning runs from seeds 241 through 243. It freezes `plans.csv` before testing seeds 251 through 258 at all three rates.

| Deployment | Whole-run mixture | Single configuration |
|---|---|---|
| Direct | Keep the source vertices and probabilities. | Keep the lowest-error source candidate under the 1% source cap. |
| Cost only | Mix adjacent target costs among source frontier vertices. | Minimize source MAE over the full grid subject to a 1% target cost cap. |
| Retuned | Mix adjacent vertices on the full target frontier. | Minimize target MAE over the full grid under the same target cap. |

The last two mixtures use the shared feasible target closest to 1% at each rate. Their means weight complete replays by selection probability. A single configuration can leave budget unused. Each test trace is replayed once per distinct candidate, with receiver records and link bytes checked for the online predictor. The `mixture` and `single` directories report test overhead, mean and worst-pattern 50 ms MAE, and paired changes relative to retuning within that deployment mode. The analysis uses the same seed bootstrap and event windows as the bidirectional experiment.

### Explain byte allocation and pre-crossing errors

The [diagnostic replay](analysis/diagnosis.py) reads a completed batch experiment. It uses the existing 24 test traces and frozen plans for the original predictor and rate-aware depth control without the high-depth floor. The primary comparison uses cost-only calibration. Output goes to a separate build directory.

```sh
.venv/bin/python -m analysis.diagnosis build/batches-RUN_ID
python3 -m analysis.plot_diagnosis build/diagnosis-RUN_ID
```

The four cost components in `seeds.csv` and `means.csv` sum to total link overhead in percent. Each packet stays in its originating episode. An upstream record costs 40 bytes across both links, including both shims. A bottleneck record adds 12 bytes when it shares a shim and 20 otherwise. The bottleneck contribution is split among pre-crossing traffic in the same episode (`before`), other packets in crossing episodes (`other`), and episodes without a crossing (`miss`).

The 50 ms error window includes earlier departures from the preceding episode when they fall within the window. Their count and contribution appear in `tail_points` and `tail_error`. Time segments and sampler states each partition the full-window error. State counts distinguish departures from actual records. For the active state spell, `elevated_early` and `burst_early` measure the fraction of events with a strictly positive entry lead. The corresponding `_record` fields require a record before the crossing in dequeue order. The auxiliary `mae50pkt` uses exactly the last 50 departures before each crossing.

Two offline interventions start from the calibrated single configurations. Each swaps one rule between the two samplers on both ports. The `quiet` intervention exchanges QUIET change limits. The `watch` intervention exchanges WATCH triggers, including the port-specific far horizon or depth threshold. Each sampler keeps its BURST trigger and gives it priority. Both interventions use the original recovery and sampling rules and report the resulting overhead without retuning.

In `differences.csv`, each row subtracts the reference from the first estimate. The [figures](analysis/plot_diagnosis.py) show depth minus predictive gaps for the frozen plans and modified minus original changes for the interventions. The 95% intervals use 5,000 paired resamples of eight complete test seeds.

### Combine depth-triggered WATCH with predictive BURST

The optional `watch_depth` section changes the WATCH condition in the [P4 egress control](p4src/telemetry.p4). At a normal update, crossing the event threshold or projecting a crossing within the near horizon selects BURST first. Otherwise, reaching the configured queue depth selects WATCH. The far projection remains in the telemetry record. Omitting the section retains the far-projection WATCH condition. Both modes use the same state registers, recovery logic, and packet format.

```yaml
watch_depth:
  packets: 56
  rule: margin
```

The [parameter generator](control/generate_p4_params.py) accepts a base depth from 1 through the event threshold. Only the egress selected by `port_epoch` scales the base depth. The `depth` rule leaves it unchanged. The `delay` rule scales depth by the reference epoch divided by the local epoch. The `margin` rule applies the same ratio to the remaining distance to the event threshold. The generator rounds the scaled quantity down and clips the resulting depth to the valid range. For example, with a 96-packet event threshold, a 5 ms reference epoch, and a 2.5 ms local epoch, the example sets WATCH at 16 packets on the selected egress and 56 elsewhere.

The [hybrid experiment](experiments/hybrid.py) takes the three completed experiments containing the calibration traces. It scores 1,152 hybrid candidates per rate using WATCH depths of 4 through 96 in steps of 4, all three scaling rules, near horizons of 1, 2, 4, or 8 epochs, and QUIET rise limits of 3, 4, 6, or 8 packets. The original predictive and rate-aware depth controls reuse their full tuning grids from the batch experiment. All three disable the high-depth sampling floor.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.hybrid build/batches-RUN_ID \
    --holds build/calibration-RUN_ID --fanin build/fanin-RUN_ID --workers 9
.venv/bin/python -m analysis.hybrid build/hybrid-RUN_ID
python3 -m analysis.plot_hybrid build/hybrid-RUN_ID
```

The [analysis](analysis/hybrid.py) uses the same source weighting, cost-only calibration, direct transfer, and local retuning as the batch experiment. It freezes all plans before collecting seeds 261 through 268 at 500, 1,000, and 2,000 packets/s. The cost-calibrated hybrid single configuration runs online. Replay checks its records and link overhead, then evaluates all three samplers on the same test traces.

The primary comparison uses cost-only calibration of whole-run mixtures at a common tuning overhead of 1%. The single-configuration comparison uses a 1% tuning cap. Both report achieved overhead, average and worst-batch 50 ms MAE, and the 10 and 25 ms sensitivity windows. The [plots](analysis/plot_hybrid.py) show deployment results and paired differences by batch size and rate. Positive control-minus-hybrid differences indicate lower error or overhead for the hybrid.

### Compare five sampling families across workloads

The [baseline comparison](analysis/baselines.py) replays five samplers on three completed T1 workloads. Supply the experiment directories containing the calibration and test traces.

```sh
.venv/bin/python -m analysis.baselines \
    --holds build/calibration-RUN_ID \
    --fanin build/fanin-RUN_ID --retune build/retune-RUN_ID \
    --batches build/batches-RUN_ID --hybrid build/hybrid-RUN_ID \
    --workers 9
python3 -m analysis.plot_baselines build/baselines-RUN_ID
```

| Workload | Tuning seeds | Test seeds |
|---|---|---|
| Controlled queues | 191 through 193 | 201 through 208 |
| UDP fan-in | 211 through 213 | 231 through 238 |
| Random UDP batches | 241 through 243 | 261 through 268 |

At each workload and service rate, the search covers 40 predictive settings, 6,408 rate-aware depth settings, 32 fixed change thresholds, 31 periodic intervals, and 31 event-triggered intervals. Both state machines disable the high-depth sampling floor. Fixed change sampling compares every dequeue with the last reported depth using an absolute threshold of 1 through 32 packets. Periodic and event-triggered sampling independently choose a period of 2 through 32 packets. Event-triggered sampling also reports every dequeue at or above 96 packets without restarting the periodic counter. All samplers report the first packet and enforce the same 100 ms maximum silence.

The primary comparison matches expected tuning overhead at 1% using probability-weighted whole-run replays. Additional targets are 0.90%, 0.95%, 1.05%, and 1.10%. For each target, the analysis also selects the lowest-error single setting under the tuning cap from the full grid. It freezes all settings and probabilities before test replay. Both modes minimize 50 ms pre-crossing MAE and reuse the same settings for the 10 and 25 ms windows.

Each workload directory contains tuning scores, frozen plans, per-seed results, mean and worst-pattern errors, paired differences, and measured cost gaps. The top-level `summary.csv` weights workloads equally, with equal weight for each rate and traffic pattern within a workload. The top-level `differences.csv` subtracts predictive sampling from each control and includes shorter-window comparisons with the rate-aware depth control at 1%. The 95% intervals use 5,000 paired bootstrap resamples of complete seeds within each workload, preserving the pairing across rates and patterns. The [plots](analysis/plot_baselines.py) show MAE against achieved link overhead, paired gaps by tuning budget, and sensitivity to the reconstruction window.

### Tune and score different reconstruction windows

The [window comparison](analysis/window_tuning.py) uses the same five input directories and seed split as the baseline comparison. It tunes predictive and rate-aware depth sampling separately for 50, 25, and 10 ms. Each selected schedule supplies the same reports for all three scoring windows.

```sh
.venv/bin/python -m analysis.window_tuning \
    --holds build/calibration-RUN_ID \
    --fanin build/fanin-RUN_ID --retune build/retune-RUN_ID \
    --batches build/batches-RUN_ID --hybrid build/hybrid-RUN_ID \
    --workers 9
```

Plan names end with the tuning window in milliseconds. For each workload and service rate, `cap` minimizes expected tuning MAE under a 1% overhead cap by mixing whole runs. It stops at the cheapest minimum if the error plateaus. The `matched` plans use the highest common expected cost up to 1% on the decreasing portions of all six tuning curves. The `single` plans choose one setting under the cap. For exact ties in 10 ms tuning error, `tiecap-10` and `tiesingle-10` minimize 50 ms tuning error before comparing costs. The original plans break ties by cost.

The command prints its output directory under `build/`. Each workload has `tuning.csv`, frozen choices and probabilities in `plans.csv`, and paired test results in `seeds.csv`. In `summary.csv`, `penalty50` subtracts the 50 ms MAE of the corresponding 50 ms selection from the current plan's 50 ms MAE. The same rule applies to `penalty25` and `penalty10`. Tie checks use the original cap or single selection as the reference. `differences.csv` reports depth minus predictive estimates and paired seed intervals. Reported test costs can differ from the tuning targets.

### Tune one history for both 50 ms and 10 ms queries

The [joint experiment](experiments/joint.py) reads the three `tuning.csv` files from a completed window comparison. It freezes the choices for every query mix, compiles the online settings and collects 72 new T1 traces. Run it with the T1 prerequisites above. The first line gives the output directory.

```sh
.venv/bin/python -m experiments.joint build/window-tuning-RUN_ID
.venv/bin/python -m analysis.joint build/joint-RUN_ID --workers 6
python3 -m analysis.plot_joint build/joint-RUN_ID
```

The [analysis](analysis/joint.py) minimizes `(1 - w) * MAE50 + w * MAE10` using the same reports for both windows. The suffix in `matched-50` denotes **50% short queries**, the primary comparison. The result files also report this percentage as `short_query_pct`. Short-query shares range from 0% through 100% in steps of 10 percentage points. Each workload and rate keeps its common expected cost from the window comparison. The `cap` mixtures and `single` settings retain the 1% tuning cap.

| Workload | New test seeds | Rates (packets/s) |
|---|---|---|
| Controlled queues | 291 through 298 | 500, 1,000, 2,000 |
| UDP fan-in | 301 through 308 | 500, 1,000, 2,000 |
| Random UDP batches | 311 through 318 | 500, 1,000, 2,000 |

For each workload and rate, four seeds run the predictive `single-50` setting and four run the depth `single-50` setting. The schedule randomizes these assignments and run order. The analysis checks the active setting against the capture and replays both families on every departure trace. To resume an interrupted collection after all pipelines have been built, run `sudo .venv/bin/python -B -m experiments.joint build/joint-RUN_ID --collect` with the original run directory.

`conditions.csv` reports errors, overhead and crossing counts by workload and rate. `summary.csv` weights workloads equally. The `joint` score uses one selected history. The `separate` reference weights the 50 ms error of the 0% selection and the 10 ms error of the 100% selection. It assumes a different history for each query. The `extra` column subtracts that reference from the joint score. Test values can be negative because each setting minimizes tuning loss. `differences.csv` reports depth minus predictive estimates with 5,000 paired bootstrap draws of whole seeds within each workload. The [plot](analysis/plot_joint.py) uses the matched comparisons and exports `joint.pdf` and `joint.png`. Run the plotting command with a Python interpreter that has Matplotlib and access to Times New Roman.

### Compare state updates and locate crossings from received reports

The [state update comparison](analysis/immediate.py) reuses the 27 calibration runs and the 72 joint-query test runs. Supply the calibration, fan-in and batch directories used for window tuning and a completed joint experiment. Choose a new output directory. The second command reads the 144 paired runs from the refined single-setting experiment.

```sh
.venv/bin/python -m analysis.immediate build/immediate-RUN_ID \
    --holds build/calibration-RUN_ID --fanin build/fanin-RUN_ID \
    --batches build/batches-RUN_ID --joint build/joint-RUN_ID
.venv/bin/python -m analysis.crossing_visibility \
    build/refined-online-RUN_ID build/immediate-RUN_ID
```

| Policy | State selection | Recovery |
|---|---|---|
| `gated` | Growth projections at periodic updates | One level after three lower targets |
| `ratelevel` | Depth at periodic updates | One level after three lower targets |
| `prompt` | Growth projections at periodic updates | Select the target immediately |
| `epoch` | Depth at periodic updates | Select the target immediately |
| `instant` | Depth at every departure | Select the target immediately |

The replay keeps the original `gated` and `ratelevel` plans. Each new variant searches the original grid independently in each condition, with 40 growth settings or 6,408 depth settings. Both ports still check for a report on every departure, including the first report, the 100 ms refresh and the relaxed threshold for decreases below 64 packets. This comparison uses replay. The paired deployment experiment below tests two of the variants on fresh traffic.

Plan suffixes `0`, `50` and `100` give the percentage of 10 ms queries. The rest use 50 ms. The `matched` plans keep the joint experiment's expected tuning cost. If zero error is attainable at lower cost, mix the nearest zero-error settings bracketing the target, breaking equal-cost ties by label. The `cap` mixtures and `single` settings minimize error under 1% and break ties by lower cost. For equal query weights, `steps.csv` reports paired differences as `family` minus `reference`, including the effect of retuning. The reference in `differences.csv` is always `gated`.

The [receiver analysis](analysis/crossing_visibility.py) uses only reported bottleneck depths to trigger an alarm at 96 packets and rearm below 64. It matches alarms to full-log excursions and writes individual outcomes to `alarms.csv`. In `visibility.csv`, coverage includes immediate and late alarms. Delay and departure lag summarize late alarms only. Delay uses the local egress clock and excludes transit time. Reconstruction still uses the full-log window boundaries.

### Check which departures met a queue-depth threshold

The [threshold analysis](analysis/queue_queries.py) uses two independent collections. It replays the frozen `matched-50` whole-run mixtures on the 72 joint traces. For the 144 refined single-setting deployments, it reads each policy's own received reports. Both use last-value reconstruction without retuning.

```sh
.venv/bin/python -m analysis.queue_queries build/joint-RUN_ID build/refined-online-RUN_ID --workers 6
python3 -m analysis.plot_queue_queries build/queue-queries-RUN_ID
```

At each integer threshold, `actual` and `estimated` are the fractions of departures at or above that depth. Both `miss` and `false_high` divide by all departures in the event window. Their sum (`wrong`) is the misclassified fraction. The absolute difference (`share_error`) measures the error in the estimated fraction. It is computed within each event and configuration before averaging. The `joint` rows weight the 50 ms and 10 ms scores equally.

The first command prints a directory under `build/`. The [plots](analysis/plot_queue_queries.py) export PDF and PNG files there.

- `seeds.csv` gives each setting or mixture's scores by workload, rate, seed, window and threshold. Each pattern receives equal weight after averaging its observed crossings.
- `summary.csv` averages rates within a seed and gives workloads equal weight overall. Differences subtract predictive from depth. Paired 95% intervals use 5,000 draws of whole seeds within each workload. They cover all metrics at 64 packets and the joint `wrong` and `share_error` curves at every threshold.
- `contributions.csv` sums `wrong` over thresholds 1 through 63, 64 through 95 and 96 through 128 before resampling. These three contributions add to MAE in packets. A true depth of 65 and estimate of 62 disagree at 63, 64 and 65, contributing one error to the first range and two to the second.

### Replay MAWI packet arrival times

The [MAWI experiment](experiments/mawi.py) uses arrival times from the 14:00 [Samplepoint-F captures](https://mawi.wide.ad.jp/mawi/samplepoint-F/2023/) in 2023. April 3 is the pilot, May 1 through 3 supply the nine tuning runs, and June 1 through 8 supply the 24 test runs. The reader accepts full gzipped captures or prefixes containing the first 30,000 records. These commands fetch only the prefixes and use a new run directory.

```bash
make build/bin/p4ctl
captures=build/mawi-captures
run=build/mawi-run
mkdir -p "$captures"
for day in 20230403 2023050{1..3} 2023060{1..8}; do
    file="${day}1400.pcap.gz"
    curl --fail --location --retry 3 --range 0-1572863 \
        "https://mawi.wide.ad.jp/mawi/samplepoint-F/2023/$file" -o "$captures/$file"
done
.venv/bin/python -m experiments.mawi "$run" --extract "$captures"
sudo .venv/bin/python -B -m experiments.mawi "$run" --calibrate
.venv/bin/python -m experiments.mawi "$run" --tune
sudo .venv/bin/python -B -m experiments.mawi "$run" --test
.venv/bin/python -m analysis.mawi "$run"
python3 -m analysis.plot_queue_queries "$run" --mawi
```

Use a Python installation with Matplotlib and Times New Roman for the plot. Rerun `--calibrate` or `--test` to resume that collection. Each keeps the first complete capture of a schedule and saves incomplete attempts separately.

Within each prefix, the most frequent ordered Ethernet address pair determines the direction. The [archive FAQ](https://mawi.wide.ad.jp/mawi/faq.html) describes the directional filter and timestamp precision. The runner takes the running maximum of the microsecond timestamps, sends ties back to back and uses one fixed-size UDP flow. It scales the directional sample's mean gap to 1/1.6 nominal service intervals, then takes the first 18 nonoverlapping segments of 256 packets. If a segment would exceed 108 packets of unfinished work at the nominal service rate, the runner stretches its gaps uniformly until the peak is 108. Segments are separated by 260 service intervals. The observed bottleneck queue determines crossings.

- `dates.csv` reports prefix statistics. `segments.csv` lists the ideal peaks before and after dilation and the applied time factor.
- `mawi/tuning.csv` and `mawi/plans.csv` record the original grid scores and frozen equal-weight 50/10 ms selections. Each rate runs four test dates per online policy. The [analysis](analysis/mawi.py) checks the online reports and replays both policies on each trace.
- `paired.csv` identifies each date by its eight-digit `seed`. The `matched` mixtures use the common tuning cost across windows, `cap` mixtures optimize the joint objective under 1%, and `single` uses one setting under 1%. Costs use the complete run. MAE sums the contributions from thresholds 1 through 63, 64 through 95 and 96 through 128. The individual classification and share metrics refer to 64 packets. `stretched_events` counts crossings in segments that needed extra dilation.
- `summary.csv` averages within runs and weights dates and rates equally. Pointwise 95% intervals for depth minus predictive differences use 5,000 paired bootstrap draws of whole dates. The plot exports `mawi.pdf` and `mawi.png`.

### Compare MAWI segments with and without additional dilation

The [stratified analysis](analysis/mawi_strata.py) reuses the complete MAWI test runs and frozen `matched`, `cap` and `single` plans. It assigns each crossing to the segment containing its triggering departure. Window membership and report history still follow the full departure sequence. Matching expected overhead applies to whole runs.

```bash
.venv/bin/python -m analysis.mawi_strata "$run"
python3 -m analysis.plot_mawi_strata "$run/strata"
```

The `strata/` directory contains per-crossing scores in `events.csv`, paired policy differences in `daily.csv` and date averages in `summary.csv`. The [plot](analysis/plot_mawi_strata.py) exports the daily pairs and their means as PDF and PNG. Each row identifies the 50 ms, 10 ms or equal-weight joint query. The `base` segments use the daily time scale alone. The `stretched` segments also had their gaps increased to limit ideal peak work.

- `paired` compares means within each group. It uses dates with crossings in both groups at every rate. The `contrast` is the stretched mean minus the base mean for each policy. Its `difference` is the corresponding depth minus predictive contrast.
- `common` first intersects the IDs of segments that crossed at all three rates on that date, then repeats the paired comparison.
- `contribution` uses all dates. Dividing each group's error sum by the run's full crossing count gives two contributions that sum to the original mean. A group with no crossings contributes zero.

Rate averages give all three rates equal weight. The pointwise 95% intervals use 5,000 paired resamples of whole dates. The columns `loo_min` and `loo_max` give the range of differences after dropping one date at a time. Dilation depends on initial peak work, so the groups also differ in arrival patterns.

### Vary the replay speed of the same MAWI segments

The [speed experiment](experiments/mawi_speed.py) uses the preceding MAWI run directory as `$run`. It takes the 50 segments that needed extra dilation and keeps their original within-segment packet order. Each segment is sent three times in succession at each service rate, multiplying its previously dilated gaps by 0.96 (fast), 1.00 (reference) or 1.04 (slow). The 400 service intervals after each trial give the queue time to drain. The sampler resets on idle when the observed departure gap reaches 100 ms and the current depth is below 64 packets.

```bash
speed_run=build/mawi-speed-run
.venv/bin/python -m experiments.mawi_speed "$speed_run" --prepare "$run"
sudo .venv/bin/python -B -m experiments.mawi_speed "$speed_run" --collect
.venv/bin/python -m analysis.mawi_speed "$speed_run"
python3 -m analysis.plot_mawi_speed "$speed_run"
```

Preparation freezes the existing policy probabilities, online settings and test dates. In `orders.csv`, each segment encounters every speed in each position once across rates. All six orders occur equally often. Collection resumes from the first incomplete run when repeated.

The [analysis](analysis/mawi_speed.py) pairs the first crossing at each speed within a date, service rate and original segment. A segment contributes errors only if all three speeds cross in that run. The `fast-slow` row subtracts the slow score from the fast score for each policy. Its `difference` is the change in the gap between policies, computed as depth minus PTT-INT. The analysis averages segments within each run, then weights rates and dates equally. Pointwise 95% intervals resample dates 5,000 times, keeping speeds, rates and policies together.

- `trials.csv` and `coverage.csv` report observed peaks, idle gaps, crossings and the number of complete triplets.
- `events.csv` gives paired first-crossing scores. `costs.csv` charges both links for each 256-packet trial, including trials without a crossing.
- `daily.csv` and `summary.csv` give 50 ms, 10 ms and equal-weight joint errors. The `cost_pct` rows cover all trials at that speed (`run`) or only complete triplets (`paired`). Excluding the less bursty segments can change test overhead relative to the original tuning budget.
- `idle_summary.csv` repeats the error and cost comparison after dropping each entire triplet in which any speed follows a bottleneck departure gap below the idle reset threshold. `timing_summary.csv` also drops triplets with an internal departure gap at least that long at either hop. The [figure](analysis/plot_mawi_speed.py) uses the primary `summary.csv` and exports PDF and PNG.

### Interpolate between reports before each crossing

The [decoder comparison](analysis/interpolation.py) reuses the joint experiment's 72 traces and frozen plans. It compares both decoders on the same records at equal query weights. The 0% and 100% settings supply the separate-query reference for each decoder. No settings or mixture probabilities change.

```sh
.venv/bin/python -m analysis.interpolation build/joint-RUN_ID --workers 6
```

For each crossing, the collector linearly interpolates depth by departure number between consecutive bottleneck reports. The left report may precede the scoring window. The right report must precede the crossing, even when timestamps coincide. After the final eligible report the collector holds its value. Both windows use the same estimates where they overlap.

The command prints a new output directory under `build/`. The files `seeds.csv`, `conditions.csv` and `summary.csv` report per-seed, per-condition and overall scores. The `mae50`, `mae10` and `joint` fields use interpolation. The corresponding last-value fields are `held50`, `held10` and `held_joint`. The change in joint error is `joint - held_joint`. The columns `exact` and `inexact` split that change by whether the last reported depth matched the true depth. Both contributions use the full window denominators. The `differences.csv` file gives depth minus predictive estimates with paired 95% bootstrap intervals. Its `change` row measures how the gap shifts under interpolation.

### Vary the tuning seeds on the same joint test traces

The [tuning sensitivity analysis](analysis/tuning_sensitivity.py) takes the three initial replay collections and the completed joint experiment. It uses the original grid, last-value reconstruction and equal weights for the 50 ms and 10 ms queries.

```sh
.venv/bin/python -m analysis.tuning_sensitivity \
    --holds build/calibration-RUN_ID --fanin build/retune-RUN_ID \
    --batches build/hybrid-RUN_ID --joint build/joint-RUN_ID --workers 9
python3 -m analysis.plot_tuning_sensitivity build/tuning-sensitivity-RUN_ID
```

Each workload supplies eight alternative tuning seeds from the initial test runs (201 through 208, 231 through 238, and 261 through 268). Each of the 56 triples uses the same seeds at all three rates. At each rate, the search recomputes the common target from both policies' 50, 25 and 10 ms tuning curves. It selects matched mixtures, mixtures under a 1% cap and single settings under that cap. All choices are frozen before replay on the joint experiment's 72 test traces.

The command prints a new directory under `build/`. Each workload and rate has per-seed grid scores, `plans.csv` with the selected configurations and probabilities, and `test.csv` with one row per distinct setting and test seed. In `subsets.csv`, the `original` rows use the joint experiment's original plans. The other rows identify the tuning triple. The `gated_` and `ratelevel_` columns report each policy's scores. Unprefixed score columns give depth minus predictive differences. The `cost` and `separate_cost` gaps are in percentage points.

The [figure](analysis/plot_tuning_sensitivity.py) reads `summary.csv` and exports PDF and PNG. The file gives the original estimate, minimum, median, maximum and sign counts. Overall summaries average rates within each triple before combining one triple per workload in all 175,616 ways. The triples overlap, so the ranges describe sensitivity to tuning choices.

### Explain the ranking change with single settings

The [single-setting analysis](analysis/discreteness.py) reuses the window tuning scores and the 72 traces from the joint experiment. Both queries have weight 0.5. It writes a new directory under `build/` and leaves both inputs unchanged.

```sh
.venv/bin/python -m analysis.discreteness build/window-tuning-RUN_ID build/joint-RUN_ID --workers 9
python3 -m analysis.plot_discreteness build/discreteness-RUN_ID
```

At each workload and rate, the analysis searches five tuning caps from 0.90% through 1.10% in steps of 0.05 percentage points. Plan suffixes give the cap in percent. The primary cap is 1%. Each plan is selected on tuning scores before test replay.

| Plan | Selection |
|---|---|
| `cap` | Mix whole runs at the full expected tuning budget. |
| `single` | Choose the setting with the lowest tuning loss under the cap. |
| `reduced` | Mix at the tuning cost of that family's single setting. |
| `both-gated`, `both-ratelevel` | Give both mixtures the predictive or depth single setting's tuning cost at 1%. |
| `matched` | Retain the previous joint experiment's common cost targets and probabilities. |

The `unused` contrast subtracts `cap` from `reduced`. The `discrete` contrast subtracts `reduced` from `single`. They sum to `change`. At 1%, the mean of the two shared-cost controls splits `unused` into `sensitivity` (shared mean minus full mixture) and `allocation` (own-cost mixture minus shared mean). The targets apply to expected tuning overhead. Each row also reports actual test overhead or its change.

`summary.csv` gives equal weight to workloads. `conditions.csv` separates workloads and rates. In both files, `first25`, `next15` and `last10` sum to joint MAE. Each departure contributes half its error divided by the 50 ms window count. The final 10 ms adds half its error divided by the short window count. State columns split these contributions into underestimation and overestimation. Report counts per event count each record once. `differences.csv` gives depth minus predictive differences and 95% intervals from 5,000 paired resamples of complete seeds within each workload. The [plot](analysis/plot_discreteness.py) writes PDF and PNG.

### Refine reporting thresholds for a single setting

The [threshold search](analysis/refinement.py) reuses the 27 calibration runs and 72 test traces from the joint experiment. It minimizes the mean of the 50 ms and 10 ms errors for each workload, rate and trigger family. The primary comparison uses one setting under a 1% tuning cap.

```sh
.venv/bin/python -m analysis.refinement \
    --holds build/calibration-RUN_ID --fanin build/fanin-RUN_ID \
    --batches build/batches-RUN_ID --runs build/joint-RUN_ID \
    --workers 9 --compile
python3 -m analysis.plot_refinement build/refinement-RUN_ID
```

Each search includes the preceding one. The 10 predictive horizon pairs and 1,602 rate-aware depth triggers remain fixed as candidate sets. Each combines with the same reporting limits in packets.

| Search | QUIET | WATCH | Fall below 64 packets | Limit triples |
|---|---|---|---|---|
| `base` | 3, 4, 6, 8 | 2 | 8 | 4 |
| `quiet` | 3 through 8 | 2 | 8 | 6 |
| `watch` | 3 through 8 | 1 through 3 | 8 | 18 |
| `full` | 3 through 8 | 1 through 3 | QUIET through 8 | 63 |

At depths below 64 packets, the fall limit applies to decreases in every state. Otherwise BURST uses a one-packet limit. The tuning sweep reuses each port's state sequence across limit triples. The standard packet replay scores the frozen choices on test traces. The optional `--compile` builds all 18 primary single settings with queue observation enabled.

Each workload directory contains `tuning-RATE.csv`, `plans.csv` and `seeds.csv`. The `stage` column identifies the first search to include a candidate. Each search selects a single setting and a whole-run mixture for each of the five caps above. For example, `full-single-1.00` and `full-cap-1.00` use the full search at 1%. The `change` rows subtract the original search from the full search at 1% on each seed. The summaries and paired intervals follow the single-setting analysis above. The [plot](analysis/plot_refinement.py) shows the cumulative changes at 1% and the full search across caps.

### Explain when prediction improves reconstruction

The [event analysis](analysis/applicability.py) reuses the frozen 1% whole-run mixtures and single settings for predictive and rate-aware depth sampling. Supply the baseline comparison directory and the three original test collections.

```sh
.venv/bin/python -m analysis.applicability build/baselines-RUN_ID \
    --holds build/calibration-RUN_ID --retune build/retune-RUN_ID \
    --hybrid build/hybrid-RUN_ID
python3 -m analysis.plot_applicability build/applicability-RUN_ID
```

For each crossing, the analysis splits the preceding 50 ms at 25 and 10 ms. A dequeue exactly on an internal boundary belongs to the shorter window. Each segment contributes its sum of absolute errors divided by the number of dequeues in the full 50 ms window. The three contributions sum to the event MAE.

At a dequeue, carrying forward the previous report would incur an absolute error of `carry`. A new report removes this error immediately (`corrected`). The remaining error is split by whether the estimate is below or above the actual depth. The analysis attributes each term and report count to the sampler state at that dequeue. The gap is depth MAE minus predictive MAE. It equals the depth-minus-predictive difference in carried error plus the predictive-minus-depth difference in immediate corrections. Each configuration runs over the entire trace before probability weighting.

The [linear model](analysis/gap_model.py) fits one equation per segment and deployment mode. The reference uses a separate mean gap for each service rate. The extended model adds the mean and population standard deviation of signed queue depth changes between consecutive dequeues inside that segment. These features use the complete queue trace for retrospective analysis. Training weights give equal mass to workloads, then to seed, rate and traffic pattern combinations, then to crossings within each combination.

The analysis refits the model while holding out each entire seed and each entire workload in turn. It sums the three held-out contributions before measuring the absolute and squared errors of the estimated event gap. The telemetry configurations stay fixed in every fold.

- `segments.csv` and `summary.csv` contain per-event and aggregated queue features, report counts and error terms. `intervals.csv` gives 95% paired intervals for observed segment gaps from 5,000 complete-seed bootstrap resamples within workloads.
- `coefficients.csv` contains full-data and fold-specific fits. `predictions.csv` contains held-out event gaps and estimates. `validation.csv` reports MAE and RMSE for those estimates.
- The [plots](analysis/plot_applicability.py) show error contributions, report placement by state, and held-out performance.

### Measure the value of one report

The [report removal analysis](analysis/report_value.py) uses the same 1% whole-run mixtures and 50 ms event windows.

```sh
.venv/bin/python -m analysis.report_value build/baselines-RUN_ID \
    --holds build/calibration-RUN_ID --retune build/retune-RUN_ID \
    --hybrid build/hybrid-RUN_ID
```

Remove one bottleneck report at a time, keeping all other report positions fixed. The collector reuses the preceding report, which can predate the window, until the next report or the end of the window. The initial report has no predecessor and is excluded. A positive gain means keeping the report reduces MAE. A reversal can make the earlier value more accurate on later departures.

For a change from depth A to B, let d be the absolute change. Project each later depth onto the segment from A to B and let z be the distance from A to that projection. The signed saving at this departure is `2z - d`. The analysis checks this sum against the direct change in absolute error for each report. The `instances` column counts the report removals across all selected configurations before probability weighting.

`events.csv` gives each eligible report equal weight within its event and configuration. The columns `beneficial`, `neutral` and `harmful` give the fractions of reports that reduce, preserve or increase error. The columns `immediate` and `later` give the mean contributions to 50 ms MAE saved at the report and afterward. Their sum is the mean gain from keeping one report. The analysis applies the frozen probabilities to these event means. `summary.csv` uses the same pattern, rate, seed and workload weights as the baseline comparison.

### Separate window coverage, queue variation and reversals

The [variation analysis](analysis/variation.py) replays the same frozen 1% configurations on each full trace. It compares the primary 50 ms window with the last 50 departures before the same crossing. Both windows exclude the crossing packet and preserve earlier reports. The first included departure supplies the starting depth and its time before the crossing. Changing the window leaves the whole-run link overhead unchanged.

```sh
.venv/bin/python -m analysis.variation build/baselines-RUN_ID \
    --holds build/calibration-RUN_ID --retune build/retune-RUN_ID \
    --hybrid build/hybrid-RUN_ID
python3 -m analysis.plot_variation build/variation-RUN_ID
python3 -m analysis.plot_timing build/baselines-RUN_ID build/variation-RUN_ID
```

At each departure, let U and D be the cumulative upward and downward changes in depth since the latest report, both measured as positive magnitudes. A report resets both to zero. The absolute error is `U + D - 2 min(U, D)`. The first two terms measure accumulated variation. The last term removes changes that cancel after a reversal. The MAE gap equals the depth-minus-predictive variation gap plus the predictive-minus-depth cancellation difference.

- `windows.csv` and `window_means.csv` give per-event and weighted results. Age counts departures since the latest report. Cost is the percentage of original link bytes added over the entire run, including episodes without crossings.
- `segments.csv` and `segment_means.csv` split the primary window at 25 and 10 ms. Each segment contributes to the full-window means, with raw report and departure counts. `intervals.csv` includes the paired gap in each window and segment. The shift subtracts the 50 ms gap from the 50-departure gap for each event.
- `tails.csv` reports underestimation and overestimation probabilities at each positive integer threshold k, both for errors of at least k packets and for errors of exactly k packets. The exact contribution multiplies the depth-minus-predictive probability difference at exactly k by k. Summing these contributions recovers the MAE gap. `tail_intervals.csv` gives pointwise 95% intervals for each contribution.

The [plots](analysis/plot_variation.py) use whole-run mixtures. Both deployment modes use the same event and workload weights as the baseline comparison. Intervals use 5,000 paired bootstrap draws of complete seeds within workloads.

The [timing comparison](analysis/plot_timing.py) writes `timing.pdf` and `timing.png` to the variation directory. Use the baseline run that supplied its frozen plans. The left panel scores the final 50, 25, or 10 ms using each window's own departure count. The right panel divides errors in three disjoint intervals by the full 50 ms departure count. Only the contributions on the right add up to the 50 ms gap. Positive values indicate lower error for predictive sampling.

### Accelerate WATCH entry after a sudden queue increase

The optional `fast_watch` switch adds one condition to the normal QUIET update. The existing near projection and actual depth retain BURST priority. Otherwise, the sampler enters WATCH when either the EWMA far projection reaches the event threshold or the current depth plus the far horizon times the latest positive depth increment reaches it. The increment uses the previous epoch depth, with the same gap and idle resets as the EWMA. The extra condition cannot extend WATCH or interrupt recovery. The packet still carries the EWMA far projection.

To enable this variant, replace the `change` section in [the change-sampling configuration](config/change.yaml) with the example below. The experiment disables the high-depth floor and uses predictive WATCH on both switches. The [P4 control](p4src/telemetry.p4) reuses the existing registers and port-specific horizon shifts.

```yaml
change:
  quiet_packets: 8
  watch_packets: 2
  low_fall_packets: 8
  fast_watch: true
```

The [experiment](analysis/fast_watch.py) reuses the three tuning and test collections from the baseline comparison. It selects from the same 40 predictive configurations at each workload and rate, matching 1% expected tuning overhead for whole-run mixtures and applying a 1% tuning cap for single configurations. The original predictive and rate-aware depth configurations and probabilities come from the baseline plans.

```sh
.venv/bin/python -m analysis.fast_watch build/baselines-RUN_ID \
    --holds build/calibration-RUN_ID --fanin build/fanin-RUN_ID \
    --retune build/retune-RUN_ID --batches build/batches-RUN_ID \
    --hybrid build/hybrid-RUN_ID --workers 9
python3 -m analysis.plot_fast_watch build/fast-watch-RUN_ID
```

The analysis freezes all plans before replaying the same 72 test traces. Each workload directory records the selected settings and paired results by rate and traffic pattern. The top-level `summary.csv` gives equal weight to the three workloads. In `differences.csv`, each estimate subtracts fast WATCH from the indicated control. The [figures](analysis/plot_fast_watch.py) report paired 95% intervals from 5,000 bootstrap resamples of complete seeds within workloads.

The first 40 ms exclude the final 10 ms of the pre-crossing window. Both `early_under` and its QUIET component `quiet_under` divide the sum of positive actual-minus-reconstructed depth differences by the full 50 ms dequeue count. The fields `early` and `last10` sum to `mae50`. The separate `mae10` uses only the last 10 ms of dequeues. The field `miss` charges both links' telemetry bytes on episodes that stay below the crossing threshold as a percentage of all original traffic bytes.

### Separate fast WATCH entry from parameter selection

The [two-way ablation](analysis/watch_ablation.py) reads the completed fast WATCH comparison and the same three T1 test collections. It replays both triggers at both sets of frozen 1% settings. The primary intervention enables fast WATCH at the original predictive settings. The reverse intervention disables it at the settings selected for fast WATCH. Each pair keeps the same horizons, change thresholds, and whole-run probabilities. A trigger change can move the test overhead away from 1%.

```sh
.venv/bin/python -m analysis.watch_ablation build/fast-watch-RUN_ID \
    --holds build/calibration-RUN_ID --retune build/retune-RUN_ID \
    --hybrid build/hybrid-RUN_ID
python3 -m analysis.plot_watch_ablation build/watch-ablation-RUN_ID
```

The suffix after `/` in each plan identifies the source of its parameters. The `family` column identifies the active trigger. In both fields, `gated` denotes the original predictor and `fast` enables the extra QUIET-to-WATCH condition. All configurations and mixture probabilities come from the previous comparison. No tuning runs are needed.

- `summary.csv` reports absolute results for all four combinations in each deployment mode. Byte counts sum traffic patterns within a run before averaging runs. The workload subdirectories retain per-pattern counts.
- `trigger.csv` reports fast WATCH on minus off for each fixed parameter source. A negative MAE change indicates better reconstruction with fast WATCH. A positive byte change indicates additional overhead.
- `parameters.csv` reports the change from original parameters to fast WATCH parameters at each fixed trigger. For mixtures, the parameter choice includes the probabilities.
- The [figures](analysis/plot_watch_ablation.py) show both comparisons, the first 40 ms underestimation contribution, final 10 ms MAE, and additional bytes in crossing and noncrossing episodes. Intervals use 5,000 paired bootstrap resamples of complete seeds within workloads.

### Compare queue reconstruction with LINT

The [LINT replay](analysis/lint.py) applies [Chowdhury et al., Algorithm 1 and Section III-B](https://dl.ifip.org/db/conf/im/im2021/211967.pdf#page=4) separately at each T1 egress for queue depth. Each port reports its first observation and uses that depth to initialize both EWMAs. For each later departure, the device updates its EWMA D with the observed depth. It reports the depth when `abs(D - C) > delta * D` or the T1 silence limit of 100 ms is reached. The collector EWMA C advances only on reports. Both decoders use the raw depth on reported packets. They fill missing values with C or with the last reported depth.

```sh
.venv/bin/python -m analysis.lint build/baselines-RUN_ID \
    --holds build/calibration-RUN_ID \
    --fanin build/fanin-RUN_ID --retune build/retune-RUN_ID \
    --batches build/batches-RUN_ID --hybrid build/hybrid-RUN_ID \
    --workers 9
python3 -m analysis.plot_lint build/lint-RUN_ID
```

All policies use the T1 record format and two-link accounting. Each complete replay precedes probability weighting. The primary calculation uses floating-point EWMAs.

- `published` uses alpha 1/2 and six powers of two for delta from 1/64 through 1/2. The `q8` and `integer` sensitivity checks reuse these settings and round each EWMA update down to multiples of 1/256 or one packet, respectively. The relative comparison retains the exact dyadic threshold.
- `extended` searches alpha in {1/2, 1/4, 1/8, 1/16} and delta in steps of 1/256 from 1/256 through 1. At delta 1, an upward deviation alone cannot trigger a report.
- `floor` is a separate adaptation. It replaces the threshold with `max(delta * D, epsilon)`, using the same four alpha values, the six published delta values and epsilon from 0.25 to 4 packets in steps of 0.25.

The [five-family comparison](#compare-five-sampling-families-across-workloads) supplies frozen predictive and depth scores. The new search uses the same calibration and test splits, five budgets and primary 50 ms objective. For each grid, `ewma` optimizes the reported-stream EWMA decoder. The `frozen` rows score last-value reconstruction with those same reports. The `hold` rows select settings independently for last-value reconstruction. The 10 and 25 ms scores reuse the selections.

`tuning.csv`, `ranges.csv` and `plans.csv` record candidate scores, attainable costs and frozen selections. Mixtures use targets on the efficient frontier. Single settings use the lowest tuning error within the cap. Infeasible targets are omitted. The minimum-cost tuning endpoint and all six published settings are also evaluated at their achieved costs.

`seeds.csv` and `summary.csv` report MAE in packets and overhead as a percentage of original link bytes. The upstream charge covers both links. The downstream charge counts only incremental bytes. Fields ending in `_zero` give each port's contribution when its observed queue is empty. Each feasible workload and rate combination has equal weight. Control values use the same subset of runs. At the 1% target, `differences.csv` subtracts the named reference from each replay and gives pointwise 95% intervals from 5,000 paired bootstrap draws of complete seeds within workloads. The [plots](analysis/plot_lint.py) separate arithmetic precision, decoder changes and budget comparisons.

### Deploy predictive and rate-aware depth sampling in pairs

The [online experiment](experiments/online.py) freezes the `single-1.00` settings from the five-family comparison. Each setting minimized 50 ms MAE under a 1% tuning cap for its workload and rate. Test overhead is measured separately for each deployment.

The depth sampler adds `burst_depth` alongside `watch_depth`. Both sections accept `packets` and an independent `rule` of `depth`, `delay`, or `margin`. The generator checks that WATCH does not exceed BURST at the reference rate and after scaling on the selected port. On a normal update, reaching the BURST depth takes priority over WATCH. The packet still carries the far projection. Omitting `burst_depth` preserves predictive BURST.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.online build/baselines-RUN_ID
.venv/bin/python -m analysis.online build/online-RUN_ID
python3 -m analysis.plot_online build/online-analysis-RUN_ID
```

The runner compiles eight P4 configurations and records the settings and order in `policies.csv` and `schedule.csv`. Controlled queues use seeds 271 through 278 and random UDP batches use 281 through 288. Each seed runs at 500 and 2,000 packets/s. The 32 pairs run in random order. Within a pair, the two deployments use the same packet schedule in separate T1 networks. Each sampler runs first on four seeds per workload and rate. To resume an interrupted collection, run `sudo .venv/bin/python -B -m experiments.online build/online-RUN_ID --collect`.

The [analysis](analysis/online.py) scores the received reports on each deployment's own dequeue trace. It checks both hops and total telemetry bytes against replay, then replays the other sampler on the same trace. The main outcome is pre-crossing 50 ms MAE, averaged over events within each traffic pattern and then equally over patterns. The 10 and 25 ms windows use the same crossings. Link overhead includes all packets on both monitored links.

- `events.csv` and `scores.csv` identify the deployed sampler and the sampler being scored. Rows with matching names use the measurements.
- `pairs.csv` and `summary.csv` give depth minus predictive gaps in packets or percentage points. The deployed gap compares separate runs. The fixed-trace gap averages the two within-trace gaps. Their difference includes variation between runs. Crossing counts and columns ending in `_deployed` always describe the actual deployments.
- `shifts.csv` subtracts each seed's 500 packets/s gap from its 2,000 packets/s gap. The [figures](analysis/plot_online.py) show pointwise 95% intervals from 5,000 paired bootstrap draws of complete seeds within workloads.

### Deploy the refined settings for two queries

The [paired deployment experiment](experiments/refined.py) uses the `full-single-1.00` settings from the threshold search. Each setting minimizes the equally weighted 50 ms and 10 ms errors under the 1% tuning cap. The runner compiles 18 settings and records them in `policies.csv` before sending traffic.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.refined build/refinement-RUN_ID
.venv/bin/python -m analysis.online build/refined-online-RUN_ID --refined
python3 -m analysis.plot_refined build/online-analysis-RUN_ID
```

Controlled queues use seeds 321 through 328, fan-in 331 through 338, and random batches 341 through 348. Each seed runs at 500, 1,000 and 2,000 packets/s. The schedule randomizes the order of 72 pairs and balances the first sampler within each workload and rate. The two runs in a pair use the same packet schedule. A receiver capture timeout triggers a retry of that schedule with the same configuration. The runner keeps incomplete attempts in `failed-*` directories. To resume, run `sudo .venv/bin/python -B -m experiments.refined build/refined-online-RUN_ID --collect`.

The primary comparison scores each deployment's received records against its own queue history. The `joint` metric averages the two window MAEs. The [analysis](analysis/online.py) also scores both samplers on each of the two observed histories and averages their within-trace differences. A positive depth minus predictive MAE gap favors prediction.

- `summary.csv` reports each workload and rate, the three rates averaged within each workload, and the overall mean. It includes crossing counts, actual overhead, retries, and the number of pairs completed on the first attempt. The [figure](analysis/plot_refined.py) plots the joint error and overhead gaps from this file.
- `workloads.csv` averages the joint error gaps on fan-in and batches, then subtracts the controlled-queue gap. The 95% intervals use 5,000 bootstrap draws. Each draw resamples seeds independently within workloads, keeping all rates and both deployments together.
- `first-pass.csv` repeats the 2,000 packets/s comparison for pairs in which both runs completed on the first attempt. The main comparison retains every scheduled pair. The subset interval requires at least two pairs.

### Deploy immediate recovery and per-departure depth in pairs

The [runner](experiments/immediate.py) reads the frozen plans in `data/immediate`. To evaluate a new tuning run, substitute its `build/immediate-RUN_ID` directory. The 18 joint settings use equal weights for 50 and 10 ms under a 1% tuning cap. The 36 window-specific selections serve as replay references.

```sh
make build/bin/p4ctl
.venv/bin/python -m experiments.immediate data/immediate
.venv/bin/python -m analysis.immediate_online build/immediate-online-RUN_ID
python3 -m analysis.plot_immediate_online build/immediate-analysis-RUN_ID
```

The first two Python commands print their output directories. Use `--prepare-only` on the runner to freeze the schedules and compile the pipelines without sending packets. To start or resume a prepared schedule, run `sudo .venv/bin/python -B -m experiments.immediate build/immediate-online-RUN_ID --collect`.

Both modes use the same packet format, directional reporting rules and maximum silence interval. The flags below require `low_fall_packets` and are mutually exclusive with the fast WATCH and high-depth options.

- `prompt` sets `change.immediate_recovery`. On a normal update the port assigns the projected target, including a direct drop from BURST to QUIET. Gap and idle reset rules stay in effect.
- `instant` sets `change.per_departure` and requires both `watch_depth` and `burst_depth`. Every departure selects its state from the current depth before testing for a report, including the first packet and packets following a reset. BURST takes priority. The periodic projection remains in the record and plays no role in this decision.

Each workload has eight new seeds at 500, 1,000 and 2,000 packets/s. Controlled queues use 351 through 358, fan-in 361 through 368 and random batches 371 through 378. The 72 adjacent pairs share arrival plans and balance the first sampler in each condition. Capture timeouts retain the incomplete attempt and repeat its schedule and configuration.

The [analysis](analysis/immediate_online.py) reports depth minus predictive gaps. Positive error gaps favor prediction. The following outputs distinguish receiver measurements and replay.

- `summary.csv` reports actual deployment errors, the mean of both within-trace contrasts, their residual, link overhead and crossing counts. `workloads.csv` contrasts the average of the two multiflow gaps with the controlled gap.
- `sharing.csv` reports both policies on both traces per pair. Separate error averages the two window-specific reference errors. Extra error subtracts that reference from the joint score. The two gaps sum to the fixed-trace joint gap. The [plot](analysis/plot_immediate_online.py) reads this file and `summary.csv`.
- `first-pass.csv` includes only pairs with both first attempts complete. It averages within each rate and workload before weighting cells equally. Bootstrap draws resample seeds within each workload across all rates and retain draws with at least one complete pair per cell.
- `alarms.csv` and `visibility.csv` use only received reports to detect crossings. Complete departure logs supply the true events and reconstruction windows.

### Replay the two state update rules on MAWI arrivals

The [MAWI comparison](analysis/mawi_immediate.py) reuses the original capture directory and the frozen single settings from the paired deployment directory. It runs offline. Both policies see the same complete departure history at both switches. The plotting command uses the system Python with Matplotlib and Times New Roman.

```sh
.venv/bin/python -m analysis.mawi_immediate build/mawi-run build/immediate-online-RUN_ID build/mawi-comparison
/usr/bin/python3 -m analysis.plot_mawi_immediate build/mawi-comparison
```

At each service rate, May 1–3 supply the tuning scores for 40 immediate-recovery and 6,408 per-departure settings. Joint loss averages the 50 and 10 ms MAEs of one history. The separate reference uses the two window-specific selections. Extra error is joint loss minus this reference and can be negative on test dates.

- `tuning.csv` and `plans.csv` give the scores and selections. The numeric plan suffix is the percentage of short queries. `single` and `cap` minimize tuning error under 1% overhead with one setting and a whole-run mixture, respectively. `matched` uses the highest common tuning cost up to 1% across policies and objectives, interpolating between zero-error settings on a plateau.
- `ties.csv` counts exact ties for minimum short-window error under the cap. `tiesingle-100` breaks those ties by long-window error before cost. Only the short-window reference changes.
- `daily.csv` and `summary.csv` report errors in packets and overhead in percent for June 1–8. Each synthetic source transfers its three single-setting selections per rate and policy unchanged. Differences subtract immediate recovery from per-departure depth. Runs weight crossings equally, then rates and dates receive equal weight. The 5,000 paired bootstrap draws keep all rates together by date.
- `events.csv` retains the locally tuned single-setting scores by crossing. `strata_daily.csv` and `strata.csv` separate segments with and without extra dilation. Contributions use every date. Conditional comparisons require both groups at each rate. The [plot](analysis/plot_mawi_immediate.py) reads `summary.csv` and exports PDF and PNG.

### Check ties among window-specific settings

The [specialist comparison](analysis/specialist_ties.py) keeps the jointly tuned single settings fixed. It reads the original grid scores and replays every setting tied for the lowest 50 or 10 ms tuning MAE within the 1% cap. Use a fresh output directory. Omit `--mawi` to run only the paired deployment analysis.

```sh
.venv/bin/python -m analysis.specialist_ties build/immediate-RUN_ID build/immediate-online-RUN_ID build/specialist-comparison --mawi build/mawi-run build/mawi-comparison
```

The main output covers the 72 deployment pairs. The optional `mawi/` output uses the same analysis on one capture per rate and date.

- `candidates.csv` marks the settings chosen by two rules. On an exact tie, `cost` favors lower tuning overhead. `other` favors lower tuning error on the other window, then lower overhead. Both use the policy label to break any remaining tie.
- `traces.csv` records each distinct setting's error and overhead on each full trace. `settings.csv` averages over all traces in a condition before comparing tied candidates. One specialist applies to all seeds or dates in that condition.
- `pairs.csv` and `summary.csv` give both rules' separate-query error, joint error, extra error and overhead. Gaps subtract immediate recovery from per-departure depth. Pointwise 95% intervals resample seeds within each traffic family or dates for MAWI, keeping rates and policies paired.
- `ranges.csv` gives the minimum and maximum gaps attainable by choosing one tied specialist independently per policy, window, workload and rate. For a fixed joint gap, subtract the maximum separate-query gap to get the minimum extra error gap. These ranges describe selection sensitivity on fixed traces.

### Choose one setting per service rate across traffic families

The [shared-settings analysis](analysis/shared_settings.py) compares PTT-INT with immediate recovery (`prompt`) and per-departure depth (`instant`). It uses the 27 synthetic tuning runs, both traces of each of the 72 deployment pairs, and the 24 MAWI test captures. The MAWI comparison directory supplies only the frozen local reference. Use a new output directory.

```sh
.venv/bin/python -m analysis.shared_settings build/immediate-RUN_ID build/immediate-online-RUN_ID build/mawi-run build/mawi-comparison build/shared-settings
python3 -m analysis.plot_shared_settings build/shared-settings
```

At each rate, minimize the mean of 50 and 10 ms MAE, weighting source families equally. Break ties by mean overhead, then policy label. The 1% limit applies to each source family's mean tuning overhead. Modes ending in `_mean` limit only the average across sources.

- `choices.csv` lists each setting, sources and tuning scores. `local` uses the original single setting per family and rate. `shared` pools controlled queues, fan-in and batches and transfers the same settings to MAWI. `heldout` tunes on two synthetic families and tests on the third.
- `traces.csv` scores each distinct setting once per full trace. `pairs.csv` averages both traces of a deployment pair or uses one capture per MAWI date and rate. Gaps subtract PTT-INT from depth. Changes subtract the corresponding local score or gap on the same traces.
- `summary.csv` gives joint and per-window errors in packets, overhead in percent and the fraction of traces over 1%. Pointwise 95% intervals use 5,000 paired bootstrap draws of whole seeds within family or dates for MAWI, keeping rates together. Synthetic means exclude MAWI.
- `overhead.csv` counts individual traces over 1% before pairing and separately counts workload/rate means over 1%. The [plot](analysis/plot_shared_settings.py) exports joint gaps and per-window gap changes to PDF and PNG.

### Vary the tuning seeds for the revised policies

The [tuning analysis](analysis/immediate_sensitivity.py) keeps the 144 deployment traces fixed and reselects single settings for immediate recovery (`prompt`) and per-departure depth (`instant`). It reads the original tuning grids, the earlier 72-run joint experiment and the paired deployment directory. Use a new output directory.

```sh
.venv/bin/python -m analysis.immediate_sensitivity build/immediate-RUN_ID build/joint-RUN_ID build/immediate-online-RUN_ID build/immediate-sensitivity
/usr/bin/python3 -m analysis.plot_immediate_sensitivity build/immediate-sensitivity
```

The alternative pools are seeds 291–298 for controlled queues, 301–308 for fan-in and 311–318 for batches. Each of the 56 three-seed subsets per family applies at all rates. At each rate, minimize mean tuning MAE under a 1% mean overhead cap, breaking ties by overhead and then label. Tune for 50 ms, 10 ms and the equal-weight average separately.

- Each `seed-*.csv` gives one run's scores. In `plans.csv`, `both` replaces the original tuning errors and overheads. `cost_only` replaces overhead for eligibility and tie breaking. `error_only` replaces just the errors. The original selections remain separate.
- `traces.csv` scores each distinct selection on both traces of every test pair in its condition. `subsets.csv` gives each subset's results by rate and across rates. Errors are in packets and overhead is in percent. The `over` counts sum individual joint-setting traces above 1%. Gaps subtract immediate recovery from per-departure depth. The extra error from sharing equals joint MAE minus the mean of the two specialist errors.
- `summary.csv` reports ranges, medians and signs. It combines one triple per family in all 175,616 ways after averaging rates. `rankings.csv` counts joint winners across the three selection rules for the same combinations. The [plot](analysis/plot_immediate_sensitivity.py) shows sensitivity to overlapping tuning samples. Its ranges are distinct from confidence intervals over test seeds.

### Compare state updates on both traces of each deployment pair

The [timing analysis](analysis/update_timing.py) reads the original frozen plans from the state update comparison and replays the 144 traces of the paired deployment experiment. Use a fresh output directory.

```sh
.venv/bin/python -m analysis.update_timing build/immediate-RUN_ID \
    build/immediate-online-RUN_ID build/update-timing
```

All three policies use one setting per workload and service rate under the 1% tuning cap. The two periodic policies use growth (`prompt`) or depth (`epoch`) and adopt each new target immediately. The third policy (`instant`) selects a state from depth at every departure. Only `prompt` and `instant` ran on the switches. The replay uses each policy's own tuned thresholds.

- `traces.csv` reports both window errors, joint MAE, full-run link overhead in percent, and errors and report counts by segment and state. `pairs.csv` averages the two observed traces of each arrival plan. In `summary.csv`, left minus right gaps for `epoch` minus `prompt` and `instant` minus `epoch` sum to the `instant` minus `prompt` gap.
- `first25`, `next15`, and `last10` partition the 50 ms history at 25 and 10 ms before the crossing. Each departure contributes half its error divided by the 50 ms count. The final segment adds half its error divided by the 10 ms count. Underestimation and overestimation are positive contributions in packets. Each physical report counts once per event.
- `sharing-traces.csv` and `sharing.csv` compare the two deployed policies with their own separately tuned window settings. Each segment uses the 50 ms specialist for its long-window contribution. The final segment also uses the 10 ms specialist for its short-window contribution. Subtracting this reference from each joint contribution gives the extra error of sharing. Both summaries report pointwise 95% intervals from 5,000 paired seed resamples within each workload, keeping all rates together.

## Configure a switch

For existing interfaces `sw-in` and `sw-out`, for example:

```sh
sudo simple_switch -i 0@sw-in -i 1@sw-out --thrift-port 9090 build/ptt_int.json
```

In another terminal:

```sh
python3 control/configure_switch.py --thrift-port 9090 --switch-id 1 \
  --routes '[{"dst_ip":"10.0.0.2/32","port":1},{"dst_ip":"10.0.0.1/32","port":0}]'
python3 control/configure_queues.py --thrift-port 9090 --queue-depth 128 \
  --queue-rate 0 --ports 0,1
```

Queue capacity is in packets. Rate is packets/second; zero removes rate limiting. Set the runtime capacity to match the configured `capacity_packets`. An omitted `--ports` configures all queues. Switch IDs are 12 bits; usable forwarding ports are 0–510 (511 is BMv2's default drop port).

Forwarding uses an IPv4 longest-prefix table and preserves Ethernet addresses. Configure link-layer addressing/static neighbors for the path. Unrouted packets, expired TTLs, bad IPv4 checksums, malformed headers, and non-IPv4 frames are dropped. Valid TCP, ICMP, and IPv4 fragments are forwarded without telemetry. IPv4 options are preserved and included in checksum handling.

Inspect state with the installed BMv2 CLI:

```text
register_read state_reg 1
register_read trend_q8_reg 1
register_read sample_counter_reg 1
register_read last_report_reg 1
```

## Collect telemetry

```sh
python3 collector/parse_pcap.py --pcap capture.pcap --output telemetry.csv
```

Use `--int-port` and `--max-hops` if their configuration differs from the defaults. Each CSV row represents one declared hop record. Invalid/truncated PTT packets are excluded. Payload and Ethernet padding are never interpreted as additional records.

The prototype encapsulation is:

```text
Ethernet | IPv4 | UDP(dst=32768) | PTT shim (8 B) | hop records (12 B each) | payload
```

The first insertion saves the original UDP destination port and adds 20 bytes. Later selected hops prepend one 12-byte record; unselected hops preserve existing telemetry. Wire/CSV hop index 0 is the most recent insertion. At eight records, a selected hop sets overflow without inserting or advancing its report timestamp. Maximum addition is 104 bytes. IPv4 length and checksum are updated; modified UDP packets use the IPv4-permitted zero UDP checksum.

The hop fields are switch ID (12 bits), egress port (9), state (2), reason (3), queue depth (19), far projection (19), and timestamp low bits (32). State encodings are QUIET=0, WATCH=1, BURST=2. Reasons are QUIET sampling=0, WATCH sampling=1, BURST below current threshold=2, BURST at/above threshold=3, and freshness-forced reporting=4. The change sampler also uses INITIAL=5, RISE=6, and FALL=7. A retained BURST can report reason 2 without a new predictive transition.

Timestamps are switch-local microseconds; the wire field wraps after approximately 71.6 minutes. The collector exposes it as `hop_ts_low_us` and does not claim synchronized time across switches. The encapsulation is the paper's prototype format, not standardized INT-MD. It terminates at a collector; this implementation does not strip PTT or restore UDP ports for ordinary applications. Reserve sufficient path MTU for the added bytes.

## Parameters

| Parameter                        | Default                                |
| -------------------------------- | -------------------------------------- |
| Queue capacity / event / release | 128 / 96 / 64 packets                  |
| Minimum epoch spacing            | 5,000 µs                               |
| EWMA coefficient / scale         | 1/4 / Q8                               |
| Near / far horizons              | 2 / 8 epochs                           |
| Long-gap / idle reset            | >20,000 µs / ≥100,000 µs with q<64     |
| Downward recovery                | 3 normal lower-target epochs per level |
| QUIET / WATCH / BURST sampling   | 1/32 / 1/4 / 1                         |
| Maximum silence                  | 100,000 µs                             |
| Maximum hop records              | 8                                      |

Sampling tests the counter before incrementing, so a new port's first packet is selected. In the default mode, the instantaneous queue threshold changes the FSM only at a normal observation epoch. Initialization starts in QUIET; a long gap clears growth while retaining state and recovery evidence. Idle reset clears growth, state, and recovery only when the queue is below the release threshold. Freshness does not change the FSM and advances its timestamp only on successful insertion.

To build a different configuration without replacing the default artifact:

```sh
bash scripts/build.sh /path/to/config.yaml /path/to/output-directory
```

Supported horizons are ordered powers of two from 1 through 256; EWMA alpha is `1/(2^ewma_alpha_shift)`, with shift 1–8. Both EWMA terms and horizon shifts are generated from configuration. Sampling masks are `2^n-1`, with WATCH smaller than QUIET. The bounded parser supports 1–8 records. Idle reset and freshness are explicit durations, independent of epoch changes.

The tests establish BMv2 functional behavior; hardware resource mapping and line-rate feasibility remain outside this prototype's implementation scope.
