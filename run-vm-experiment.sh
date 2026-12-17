#!/usr/bin/env bash
#
# run-vm-experiment.sh - run one experiment in the VM, measured from the host
#
# Run on the BARE-METAL host, from the bare-metal project folder:
#
#     ./run-vm-experiment.sh e1 ubuntu
#
# What happens, in order:
#   1. host_monitor.py starts measuring the physical machine
#   2. the host records the clock difference between host and guest
#   3. the professor's project1-<exp>-linux.sh runs UNCHANGED in the guest,
#      inside tmux, so a dropped connection does not kill it
#   4. the clock difference is recorded again and the monitor stops
#   5. the guest's results and the host monitor CSV are copied into
#      vm-results/<exp>/
#
# Nothing inside the VM is modified.
#
# Options via environment variables:
#   GUEST_DIR=Downloads/scripts   folder in the guest holding the scripts
#   VM_NAME=cm-project3           libvirt domain name
#   INTERVAL=0.1                  host sampling interval in seconds

set -euo pipefail
export LC_ALL=C LANG=C

cd "$(dirname "${BASH_SOURCE[0]}")"
PROJECT="$(pwd)"

EXP="${1:-}"
GUEST_USER="${2:-}"
shift 2 2>/dev/null || true
EXTRA_ARGS=("$@")

GUEST_DIR="${GUEST_DIR:-Downloads/scripts}"
VM_NAME="${VM_NAME:-cm-project3}"
INTERVAL="${INTERVAL:-0.1}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

die()  { echo; echo "STOP: $*" >&2; exit 1; }
ok()   { echo "  OK    $*"; }
step() { echo; echo "[$1] $2"; }

[[ "$EXP" =~ ^e[0-4]$ ]] || die "usage: ./run-vm-experiment.sh <e0|e1|e2|e3|e4> <guest-username>
       Check the guest username inside the guest with: whoami"
[[ -n "$GUEST_USER" ]] || die "give the guest username, for example: ./run-vm-experiment.sh $EXP ubuntu"

OUT="$PROJECT/vm-results/$EXP"
MON_CSV="$OUT/host_monitor-$STAMP.csv"
CLOCK="$OUT/clock-$STAMP.json"
TMUX_SESSION="cmbench-$EXP"
MON_PID=""

cleanup() {
  if [[ -n "$MON_PID" ]] && kill -0 "$MON_PID" 2>/dev/null; then
    kill -TERM "$MON_PID" 2>/dev/null || true
    wait "$MON_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

echo "============================================================"
echo " VM experiment ${EXP^^}, measured on the physical host"
echo "============================================================"

# ---------------------------------------------------------------------
step "1/7" "Checking the host and finding the guest"
[[ -e /dev/kvm ]] || die "/dev/kvm missing on the host"
[[ -f host_monitor.py ]] || die "host_monitor.py is not in $PROJECT"
[[ -d cmbench_v2 ]] || die "cmbench_v2 is not in $PROJECT; run this from the project folder"
[[ "$(virsh domstate "$VM_NAME" 2>/dev/null || true)" == "running" ]] \
  || die "domain $VM_NAME is not running"

IP="$(virsh domifaddr "$VM_NAME" 2>/dev/null | awk '/ipv4/ {split($4,a,"/"); print a[1]; exit}')"
[[ -n "$IP" ]] || IP="$(virsh domifaddr "$VM_NAME" --source arp 2>/dev/null | awk '/ipv4/ {split($4,a,"/"); print a[1]; exit}')"
[[ -n "$IP" ]] || die "could not find the guest IP address"
GUEST="$GUEST_USER@$IP"
SSH=(-o ControlMaster=auto -o "ControlPath=/tmp/cmbench-ssh-%r@%h:%p" -o ControlPersist=20m)
ok "guest $GUEST | domain $VM_NAME"

ssh "${SSH[@]}" "$GUEST" "test -f ~/$GUEST_DIR/project1-$EXP-linux.sh" \
  || die "~/$GUEST_DIR/project1-$EXP-linux.sh not found in the guest.
       Find it inside the guest with: find ~ -name 'project1-*-linux.sh'
       Then rerun with, for example: GUEST_DIR=downloads/scripts ./run-vm-experiment.sh $EXP $GUEST_USER"
ok "the professor's script is in the guest"

# ---------------------------------------------------------------------
step "2/7" "Measuring the clock difference between host and guest"
clock_offset() {
  local host_before host_after guest
  host_before="$(date +%s.%N)"
  guest="$(ssh "${SSH[@]}" "$GUEST" 'date +%s.%N')"
  host_after="$(date +%s.%N)"
  python3 -c "
import json,sys
hb,ga,ha = float(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3])
mid = (hb+ha)/2
print(json.dumps({'host_mid': mid, 'guest': ga,
                  'guest_minus_host_s': ga-mid, 'round_trip_s': ha-hb}))
" "$host_before" "$guest" "$host_after"
}
mkdir -p "$OUT"
BEFORE="$(clock_offset)"
echo "  $BEFORE"
python3 -c "
import json,sys
d=json.loads(sys.argv[1])
if abs(d['guest_minus_host_s'])>1.0:
    print('  WARN  the guest clock differs from the host by more than a second;')
    print('        install chrony in the guest or the windows will not line up.')
" "$BEFORE"

# ---------------------------------------------------------------------
step "3/7" "Starting the host monitor"
setsid python3 host_monitor.py \
  --out "$MON_CSV" \
  --project-root "$PROJECT" \
  --domain "$VM_NAME" \
  --interval "$INTERVAL" \
  --label "$EXP" &
MON_PID=$!
sleep 2
kill -0 "$MON_PID" 2>/dev/null || die "the host monitor failed to start; see the output above"
ok "monitor running (pid $MON_PID), writing $(basename "$MON_CSV")"

# ---------------------------------------------------------------------
step "4/7" "Running ${EXP^^} in the guest (the professor's script, unchanged)"
echo "  To disconnect and leave it running: Ctrl+B, then D."
echo "  Rerunning this command reconnects to it."
echo
GUEST_CMD="cd ~/$GUEST_DIR && source .venv/bin/activate 2>/dev/null; ./project1-$EXP-linux.sh ${EXTRA_ARGS[*]}"
ssh -t "${SSH[@]}" "$GUEST" \
  "command -v tmux >/dev/null || sudo apt-get install -y tmux >/dev/null;
   tmux new-session -A -s $TMUX_SESSION \"$GUEST_CMD; echo; read -r -p 'Finished. Press Enter to close.' _\"" \
  || true

# ---------------------------------------------------------------------
step "5/7" "Stopping the host monitor"
AFTER="$(clock_offset)"
echo "  $AFTER"
cleanup
MON_PID=""
python3 -c "
import json,sys
json.dump({'before': json.loads(sys.argv[1]), 'after': json.loads(sys.argv[2])},
          open(sys.argv[3],'w'), indent=2)
" "$BEFORE" "$AFTER" "$CLOCK"
ok "monitor stopped, clock record saved"

# ---------------------------------------------------------------------
step "6/7" "Checking whether the experiment finished"
# E0 writes data/<exp>/e0_validation.json; E1 to E3 write data/v2/<exp>/status.json.
read -r -d '' CHECK <<REMOTE || true
cd ~/$GUEST_DIR || exit 1
if [ -f data/v2/$EXP/status.json ]; then
  python3 -c "import json;print(json.load(open('data/v2/$EXP/status.json'))['complete'])"
elif [ -f data/$EXP/e0_validation.json ]; then
  python3 -c "import json;d=json.load(open('data/$EXP/e0_validation.json'));print(bool(d.get('ok')))"
else
  echo Missing
fi
REMOTE
COMPLETE="$(ssh "${SSH[@]}" "$GUEST" "$CHECK" 2>/dev/null || true)"
if [[ "$COMPLETE" == "True" ]]; then
  ok "${EXP^^} is complete in the guest"
else
  echo "  ${EXP^^} is NOT complete yet (check reported: ${COMPLETE:-no answer})."
  echo "  Rerun this command to resume. A new monitor file is written each time,"
  echo "  and the join step reads all of them together."
fi

# ---------------------------------------------------------------------
step "7/7" "Copying the guest results back to vm-results/$EXP/"
mkdir -p "$OUT/guest"
FOUND="$(ssh "${SSH[@]}" "$GUEST" "cd ~/$GUEST_DIR && ls -d data/v2/$EXP data/$EXP 2>/dev/null" || true)"
if [[ -z "$FOUND" ]]; then
  echo "  no results folder found in the guest; nothing copied."
  echo "  Look inside the guest with: ls ~/$GUEST_DIR/data"
else
  # shellcheck disable=SC2086
  ssh "${SSH[@]}" "$GUEST" "cd ~/$GUEST_DIR && tar czf - $FOUND" | tar xzf - -C "$OUT/guest"
  ok "copied: $(echo "$FOUND" | tr '\n' ' ')"
  ok "guest results in vm-results/$EXP/guest/"
fi
ssh "${SSH[@]}" -O exit "$GUEST" 2>/dev/null || true

echo
echo "============================================================"
echo " Done. Next, join the host measurements to the guest records:"
echo
echo "   ./join_host_windows.py --experiment $EXP"
echo "============================================================"
