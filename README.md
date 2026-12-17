# Docker vs Podman on bare metal and KVM: host-side monitoring

The main aim of this project was to check if adding a virtualization layer changes the cost of managing containers. Two experiments ran on the same PC. The first experiment tested how long Docker and Podman take to load images and create, start, stop and remove containers on bare-metal Linux, with no virtualization layer, while the second one tested the same operations inside a KVM/QEMU virtual machine, measuring the physical machine at the same time to show how much extra time and CPU the virtualization layer adds.

This repository holds both parts. [`Project1_Linux_FINAL/`](Project1_Linux_FINAL/) is the course's benchmark package, which experiment 1 ran as provided. The three scripts at the top level were written for experiment 2. A guest VM cannot see the CPU time that QEMU spends on its behalf, so figures measured inside the VM understate what virtualization really costs. These scripts measure the **physical host** while the benchmark runs in the guest, line those samples up with the guest's own records, and report what the physical machine did during every benchmark repetition.

## Two experiments

| | Experiment 1, bare metal | Experiment 2, KVM virtual machine |
|---|---|---|
| Where the benchmark ran | Linux installed directly on the PC | a Linux guest under KVM/QEMU and libvirt, on the same PC |
| Dates | 16 to 21 September 2026 | 5 to 8 October 2026 |
| What was measured | the benchmark's own figures | the benchmark's own figures in the guest, plus the physical host every 100 ms |
| Measured runs | 3,720, all complete | 3,690 (E1 stopped at 330 of 360) |
| Scripts | `Project1_Linux_FINAL/`, run as provided | the same package in the guest, plus the three top-level scripts on the host |

### Experiment 1: bare-metal Linux

The course's benchmark package, `Project1_Linux_FINAL`, ran directly on the PC (4 cores, 8 threads, Linux kernel 7.0), with no hypervisor underneath. Its scripts `project1-e0-linux.sh` to `project1-e4-linux.sh` were used as provided. No extra scripts were needed, because on bare metal the benchmark's own monitor already measures the physical machine. Every stage from E0 to E4 completed. These results are the baseline that experiment 2 is compared against.

### Experiment 2: KVM virtual machine

The same package, unchanged, ran inside a Linux guest with 8 vCPUs on the same PC. Inside a VM, the benchmark's own monitor only sees the guest. The course therefore asked for the benchmark to run normally in the guest, with a separate script on the host that starts each run over SSH and measures the physical machine while it runs. The three scripts in this repo do that. The VM was booted and settled before any timing started. While the benchmark ran, these scripts sampled the physical host and the VM's libvirt cgroup, then matched every sample to the repetition it belonged to. That made two comparisons possible.

- **VM against bare metal.** The guest's results against experiment 1 show whether the extra layer slows container management down.
- **VM against the physical host.** The host's figures against the VM's own accounting show how much work the guest cannot see.

## What the benchmark measures

The course provided the benchmark itself. It is included unchanged in [`Project1_Linux_FINAL/`](Project1_Linux_FINAL/):

- the `cmbench_v2` Python package (controller and metrics)
- the experiment scripts `project1-e0-linux.sh` to `project1-e4-linux.sh`
- the shared container image used by every group

Both experiments used this same release, `cmbench-linux-e0-e4-2.3`.

These scripts wrap that benchmark **without modifying it**. Inside the VM it runs exactly as it does on bare metal.

Both experiments ran the same five stages. Each configuration gets one unmeasured warm-up and 30 measured repetitions.

| Stage | What it measures | Configurations | Measured runs |
|---|---|---|---|
| E0 | validation of both engines, the image checksum and the monitoring | | |
| E1 | single-container lifecycle (image load, create, start, stop, container remove, image remove) | 12 | 360 |
| E2 | scalability with 2, 4 and 8 containers, sequential and concurrent | 48 | 1,440 |
| E3 | start and stop of 1 to 8 containers running an active worker for 20 s | 28 | 840 |
| E4 | images of the same size with 1, 5 and 20 layers | 36 | 1,080 |

## What's in this repo

| File | What it does |
|---|---|
| `host_monitor.py` | Samples the physical host every 100 ms, plus the VM's own CPU and memory read from its libvirt cgroup |
| `run-vm-experiment.sh` | Runs one experiment in the guest over SSH, inside tmux, and drives the monitor from the host |
| `join_host_windows.py` | Cuts the host samples into the guest's repetition windows and computes statistics per configuration |
| `Project1_Linux_FINAL/` | The course's benchmark package, unchanged. Its own `README.md` and `START_HERE.md` document it |

## How it works

```
 Physical host (bare-metal Linux)                  KVM/QEMU guest (libvirt)
+---------------------------------+  SSH + tmux  +-----------------------------+
| run-vm-experiment.sh            | -----------> | project1-<exp>-linux.sh     |
|   - host_monitor.py (100 ms)    |              |   (course benchmark,        |
|   - host/guest clock offset     |              |    unchanged)               |
|                                 | <----------- | one record per repetition   |
| join_host_windows.py            |   results    |                             |
+---------------------------------+              +-----------------------------+
```

`run-vm-experiment.sh` runs these 7 steps:

1. Checks the host and finds the guest.
2. Measures the clock difference between host and guest.
3. Starts `host_monitor.py`.
4. Runs the course's experiment script in the guest over SSH, inside tmux, so a dropped connection does not kill it.
5. Stops the host monitor.
6. Checks whether the experiment finished.
7. Copies the guest's results back to `vm-results/<exp>/`.

`join_host_windows.py` then reads the guest's record of each repetition (engine, operation, start time) and reports what the physical machine did in that window.

### Design choices

- **Same arithmetic as bare metal.** `host_monitor.py` imports `host_snapshot` and `host_delta` from the course's `cmbench_v2.metrics` rather than measuring independently. The host columns therefore have the same names and units as the bare-metal results.
- **VM cost read from the cgroup.** The `vm_*` columns come from the domain's scope under `/sys/fs/cgroup/machine.slice`. They split the VM's CPU into vCPU threads (guest instructions) and emulator threads (QEMU device emulation, which is pure overhead).
- **Cumulative counters.** A window's usage is the difference between its first and last sample, so the sampling rate affects resolution, not accuracy.
- **Nothing lost on interruption.** The monitor CSV is flushed line by line. If an experiment stops early, running the same command again resumes it.
- **Clock alignment.** The host-guest clock offset is recorded for each run, so guest timestamps map onto host samples.

## Requirements

- **Host:** KVM, QEMU, libvirt, Python 3 with the `cmbench_v2` requirements, and SSH access to the guest
- **Guest:** openssh-server, Docker, Podman, cgroup v2 with the systemd driver, psutil (system-wide or in a `.venv` inside `GUEST_DIR`), a copy of `Project1_Linux_FINAL/` and the image archive built on bare metal

## Usage

### Experiment 1, bare metal

Run the course's package directly on the host. It installs anything missing, builds the image and its archive `artifacts/cmbench-native.tar`, then runs E0 to E4. If it stops, running the same command again resumes it.

```bash
cd Project1_Linux_FINAL
chmod +x *.sh
GROUP_ID=G1 MACHINE_ID=M01 ./start-from-zero.sh
```

### Experiment 2, KVM virtual machine

In the guest, copy `Project1_Linux_FINAL/` over and put the image archive built on bare metal in its `artifacts/` folder. `GUEST_DIR` must point at that copy.

On the host, copy the three scripts into `Project1_Linux_FINAL/`, next to `cmbench_v2`, because they import it from there. Run every experiment from that folder.

```bash
cp host_monitor.py run-vm-experiment.sh join_host_windows.py Project1_Linux_FINAL/
cd Project1_Linux_FINAL
chmod +x host_monitor.py run-vm-experiment.sh join_host_windows.py
virsh list --all                     # the VM must be running and settled

./run-vm-experiment.sh e1 <guest-user>
python3 join_host_windows.py --experiment e1 --results vm-results/e1
```

Run `whoami` in the guest to find `<guest-user>`. E0 takes a few minutes, while E1 to E4 take an hour or more each. To leave a run going, press `Ctrl+B` then `D`. Run the same command again to reconnect. When it finishes, press Enter so the script can stop the monitor and copy the results back.

Optional settings, passed as environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `GUEST_DIR` | `Downloads/scripts` | folder in the guest that holds the course scripts |
| `VM_NAME` | `cm-project3` | libvirt domain name |
| `INTERVAL` | `0.1` | host sampling interval in seconds |

```bash
GUEST_DIR=scripts/Project1_Linux_FINAL VM_NAME=ubuntu24.04 ./run-vm-experiment.sh e1 <guest-user>
```

Before measuring, check two things in the guest:

- **Same image as bare metal.** The image archive must be the one built on bare metal, not one the guest built itself. Compare `sha256sum artifacts/cmbench-native.tar` on both sides.
- **No bare-metal results.** The benchmark reuses any finished experiment it finds, so a copied `data/` folder makes the run exit in seconds having measured nothing.

## Output

For each experiment, in `vm-results/<exp>/`:

| File | Contents |
|---|---|
| `guest/` | the benchmark's own results from the VM |
| `host_monitor-<stamp>.csv` | what the physical host was doing |
| `host_monitor-<stamp>.meta.json` | monitor configuration and sample count |
| `clock-<stamp>.json` | host and guest clock difference |
| `host_windows_per_run.csv` | one row per repetition |
| `host_windows_per_config.csv` | mean, standard deviation, CV and 95% Student-t confidence interval per configuration |

Columns that only exist in the VM context:

| Column | Meaning |
|---|---|
| `vm_cpu_s` | total CPU used by the whole VM, all QEMU threads |
| `vm_vcpu_cpu_s` | the part running the guest's own instructions |
| `vm_emulator_cpu_s` | QEMU emulating devices and virtual I/O |
| `vm_emulator_share` | emulation as a fraction of `vm_cpu_s` |
| `vm_memory_bytes` | memory charged to the VM on the host |

## Reading the results correctly

Two comparisons are sound, because both sides come from the same monitor over the same window:

- `host_cpu_s` against `vm_cpu_s` shows how much more the machine did than the VM's own accounting records.
- `vm_emulator_share` is the hypervisor's own cost as a percentage.

One comparison is **not** sound. Host windows from experiment 2 cover a whole repetition, including its quiet periods, while the figures from experiment 1 cover one CLI call. Dividing one by the other gives roughly 6x and measures window length, not overhead. To compare the two experiments, use the benchmark's own figures from each side.

## Results

### Experiment 2 against experiment 1 (VM against bare metal)

- **Latency.** E2 gives the cleanest comparison, with all 1,440 runs complete on both sides. In the 19 configurations where both sides were stable (CV under 10%), leaving stop aside, the VM took a median 14% longer than bare metal, from 0.85x to 1.36x.
- **Stop as a control.** The container ignores SIGTERM, so the engine waits out its 10 s timeout. A single stop took about 10.2 s in both contexts, and 8 sequential stops about 81 s.
- **CPU seen by the guest.** Total CPU measured inside the guest came out about 5% below bare metal in E2 (median 0.95), even though operations took longer. The guest cannot see QEMU's share, which is why experiment 2 also measured the host.
- **Image layers (E4).** In both contexts, going from 1 to 20 layers made image load about 2.5 times slower for Docker and more than 4 times slower for Podman, and Podman loaded faster than Docker at every layer count. In the VM, create and start stayed flat whatever the layer count.

### Inside experiment 2 (VM against the physical host)

| Median per configuration | E1 | E2 | E3 | E4 |
|---|---|---|---|---|
| Host CPU divided by the VM's own cgroup CPU | 1.18 | 1.15 | 1.02 | 1.16 |
| QEMU device emulation as a share of VM CPU | 11.3% | 8.4% | 0.6% | 9.4% |

- In E1, E2 and E4 the physical host did 15 to 18% more CPU work than the VM's cgroup recorded.
- In E2 the emulation share fell as containers were added, from 10.8% with 2 containers to 8.7% with 4 and 7.2% with 8.
- Both figures drop in E3, because the active workers' own CPU time makes up most of what the VM uses.

## Limitations

- Everything ran on one PC, so the 30 repetitions are technical repetitions on that machine. The results describe that PC, not Linux hosts in general.
- The guest had 8 vCPUs on a host with 8 threads, so the host monitor shared the CPU with the guest.
- In the VM, E1 stopped at 330 of its 360 runs.
- The E4 host figures average the three image variants. `join_host_windows.py` was then fixed to split them by `image_variant`, but the PC was no longer available to rerun it. The E4 layer-count results come from the guest's own data, which is complete.

## Troubleshooting

| Problem | Fix |
|---|---|
| "Python package psutil is required" | The virtual environment is missing from the guest folder the script uses. Create it there, not in a parent folder. |
| The run finishes in seconds and reports the experiment complete | Bare-metal results are sitting in the guest. Move the `data/` folder aside and run again. |
| "project1-e1-linux.sh not found in the guest" | `GUEST_DIR` points at the wrong folder. The error message lists where the course scripts actually are. |
| "domain <name> is not running" | Check the real name with `virsh list --all`, then pass it with `VM_NAME=<name>`. |
| The join reports most repetitions skipped | The monitor was not running. Start experiments through `run-vm-experiment.sh`, not by hand in the guest. |

## Credits

Built for the Unix System Administration course at EPITA. The benchmark framework (`cmbench_v2`), the experiment scripts and the experimental protocol were provided by the course instructor. They are included unchanged in `Project1_Linux_FINAL/` so both experiments can be reproduced.
