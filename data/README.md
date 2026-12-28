# Reproducing the measurements

Run all commands from the repository root. Use Python 3.10 or later. The small tables are plain CSV. The five ZIP files contain switch observations and receiver records from 523 synthetic-traffic runs. They also contain the configurations and schedules needed for the corresponding analyses. Download the complete repository with its binary files.

## Start with the 72 paired deployments

Run `python3 -m analysis.reproduce` using the standard library. The inputs are [deployment/pairs.csv](deployment/pairs.csv) and [deployment/sharing-pairs.csv](deployment/sharing-pairs.csv).

Each row identifies a workload, service rate in packets/s, and seed. Each of the three workloads has eight seeds at 500, 1,000, and 2,000 packets/s. A pair shares one planned arrival sequence between two deployments. Each deployment has its own observed departure times.

| Field | Interpretation |
|---|---|
| holds, fanin, batches | Controlled queues, UDP fan-in, and random batches |
| prompt, instant | PTT-INT with immediate recovery and per-departure depth |
| mae50, mae10 | Mean absolute error in packets for the 50 ms and 10 ms pre-crossing queries |
| joint | Arithmetic mean of the two window errors using one setting |
| cost | Added link bytes as a percentage of the original bytes summed over both hops |
| specialist50, specialist10 | Window errors when each query has its own setting |
| separate, extra | Mean specialist error and the difference between joint and separate error |

The first table scores each policy on its own deployment. The second evaluates both policies on both traces in each pair. Its separate-settings reference gives each query a fresh budget. The difference in sharing costs is 0.0389 packets. Adding the separate-settings gap of −0.0292 gives the cross-replay gap of 0.0097. All signed gaps use depth minus PTT-INT.

The main comparison averages events within each traffic pattern, then weights patterns equally. The balanced design gives each pair equal weight in the overall mean. The 95% intervals use 5,000 bootstrap draws of seeds within each workload, with all rates for a given seed drawn together.

## Recompute from packet records

Install PyYAML as described in the [project README](../README.md#replay-packet-records-and-render-figures). Run any row independently. Each command extracts the selected dataset into temporary storage and writes results to a new directory under `build/`. No switch processes run during replay.

| Command | Records and purpose | Reference results |
|---|---|---|
| `python3 -m analysis.reproduce --replay` | [144 deployments](deployment/runs.zip), 72 pairs, both queries and specialists | [Measured and fixed gaps](deployment/summary.csv), [sharing](deployment/sharing.csv), [crossing detection](deployment/visibility.csv) |
| `python3 -m analysis.reproduce --replay baselines` | [27 tuning and 72 test runs](captures/baselines.zip). Replay uses the 72 tests and the published five-policy settings | [MAE and cost](baselines/summary.csv) |
| `python3 -m analysis.reproduce --replay joint` | [72 fresh traces](captures/joint.zip), eleven query weights | [Window trade-offs](joint/differences.csv) |
| `python3 -m analysis.reproduce --replay online` | [64 deployments](captures/online.zip), two service rates | [Rate contrasts](online/shifts.csv) |
| `python3 -m analysis.reproduce --replay refined-online` | [144 deployments](captures/refined-online.zip), refined thresholds | [Joint errors](refined-online/summary.csv) |

The archives retain switch-local timestamps, queue depths, byte counts, per-packet report fields, and traffic pattern labels. Receiver host timestamps and IP addresses are omitted. The two records for a packet are joined by switch, port, and departure order. The main study includes the traffic schedules of eight incomplete attempts under the original failed-run directory names. The analysis counts these attempts for the first-pass check and scores the first complete run in each position.

## Retune or test a different update rule

The following commands unpack the original inputs into a fresh working directory. The baseline command searches the full grid on the 27 tuning traces before testing. This takes longer than replaying the frozen choices. The timing command compares three state update rules on the 144 deployment traces.

~~~sh
mkdir -p build
work=$(mktemp -d build/records-XXXXXXXX)
python3 -m zipfile -e data/captures/baselines.zip "$work/base"
python3 -m zipfile -e data/deployment/runs.zip "$work/runs"
python3 -m analysis.baselines \
    --holds "$work/base/calibration" --fanin "$work/base/fanin" \
    --retune "$work/base/retune" --batches "$work/base/batches" \
    --hybrid "$work/base/hybrid" --workers 4
python3 -m analysis.update_timing data/immediate "$work/runs" "$work/timing" --workers 4
~~~

The [state update settings](immediate/) also support a new deployment using the [T1 procedure](../README.md#deploy-immediate-recovery-and-per-departure-depth-in-pairs). The main joint setting is named `single-50` because half of the queries use the short window.

## Figures and additional analyses

`python3 -m analysis.plot_paper` reads the published CSVs. Its [figure index](../analysis/plot_paper.py) maps each number to its input directory and plotting routine. The command produces 20 PDF and PNG pairs without modifying the inputs. Figure 2 depicts the system architecture.

The [update timing](update-timing/), [shared settings](shared-settings/), [specialist ties](specialist-ties/), and [tuning sensitivity](immediate-sensitivity/) tables give the decomposition and robustness checks. The [window tuning](window-tuning/), [report value](report-value/), and [WATCH ablation](watch-ablation/) tables cover the window-specific and sampling comparisons. The [experiment descriptions](../README.md) give the commands for each study.

## Public traffic source

The MAWI directories contain results from replaying scaled arrival times. The original captures remain at the [MAWI Samplepoint-F archive](https://mawi.wide.ad.jp/mawi/samplepoint-F/2023/). The [download and replay instructions](../README.md#replay-mawi-packet-arrival-times) use the first 30,000 records per day. April 3, 2023 was the pilot, May 1–3 were tuning dates, and June 1–8 were test dates. The [extraction code](../experiments/mawi.py) selects the busiest direction and constructs the packet schedule. The [speed experiment](../experiments/mawi_speed.py) varies the interarrival times of the same selected segments.
