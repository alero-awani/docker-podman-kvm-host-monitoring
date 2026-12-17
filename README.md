# Docker vs Podman on KVM: host-side monitoring

Scripts that run a Docker and Podman container benchmark inside a KVM/QEMU virtual machine while measuring the **physical host** at the same time.

A guest VM cannot see the CPU time that QEMU spends on its behalf, so figures measured inside the VM understate what virtualization really costs. These scripts measure from the host, line those samples up with the guest's own records, and report what the physical machine did during every benchmark repetition.

Built for a group project in the Unix System Administration course at EPITA (Project 3, Group 1). The project compared Docker and Podman on bare-metal Linux and in a Linux VM on the same PC.

## Context

The course provided the benchmark itself, which is **not included in this repository**:

- the `cmbench_v2` Python package (controller and metrics)
- the experiment scripts `project1-e0-linux.sh` to `project1-e4-linux.sh`
- the shared container image used by every group

These scripts wrap that benchmark **without modifying it**. Inside the VM it runs exactly as it does on bare metal.

The benchmark times container lifecycle operations (image load, create, start, stop, container remove, image remove) for 1, 2, 4 and 8 containers, in sequential and concurrent mode. Each configuration gets one unmeasured warm-up and 30 measured repetitions.

## What's in this repo

| File | What it does |
|---|---|
| `host_monitor.py` | Samples the physical host every 100 ms, plus the VM's own CPU and memory read from its libvirt cgroup |
| `run-vm-experiment.sh` | Runs one experiment in the guest over SSH, inside tmux, and drives the monitor from the host |
| `join_host_windows.py` | Cuts the host samples into the guest's repetition windows and computes statistics per configuration |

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
- **Guest:** openssh-server, Docker, Podman, cgroup v2 with the systemd driver, a Python virtual environment, the course's container and the image archive built on bare metal

## Usage

Put the three scripts in the host folder that contains `cmbench_v2`, because they import it from there.

```bash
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

One comparison is **not** sound. Host windows cover a whole repetition, including its quiet periods, while the bare-metal figures cover one CLI call. Dividing one by the other gives roughly 6x and measures window length, not overhead.

Guest-side CPU is lower than bare metal while latency is higher. That is expected, because the guest cannot see the hypervisor's share and undercounts. That gap is the reason this monitoring exists.

## Results from our campaign

From Group 1's KVM runs, where E2 completed all 1,440 measured runs (48 configurations of 30 repetitions):

- QEMU device emulation took a median of 11% of the VM's CPU time in E1 and 8% in E2, and up to 16% in some configurations.
- The physical host did a median of 15 to 18% more CPU work than the VM's own cgroup accounting recorded.

## Troubleshooting

| Problem | Fix |
|---|---|
| "Python package psutil is required" | The virtual environment is missing from the guest folder the script uses. Create it there, not in a parent folder. |
| The run finishes in seconds and reports the experiment complete | Bare-metal results are sitting in the guest. Move the `data/` folder aside and run again. |
| "project1-e1-linux.sh not found in the guest" | `GUEST_DIR` points at the wrong folder. The error message lists where the course scripts actually are. |
| "domain <name> is not running" | Check the real name with `virsh list --all`, then pass it with `VM_NAME=<name>`. |
| The join reports most repetitions skipped | The monitor was not running. Start experiments through `run-vm-experiment.sh`, not by hand in the guest. |

## Credits

Group project for the Unix System Administration course at EPITA. The benchmark framework (`cmbench_v2`), the experiment scripts and the experimental protocol were provided by the course instructor and are not included here.
