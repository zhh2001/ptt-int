#!/usr/bin/env bash
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEFAULT_OUTPUT="$REPO_ROOT/build"
FLAGS=()
if [[ "${1:-}" == --observe ]]; then
  FLAGS+=(-DPTT_QUEUE_TRACE)
  DEFAULT_OUTPUT="$DEFAULT_OUTPUT/observe"
  shift
fi
CONFIG="$(realpath "${1:-$REPO_ROOT/config/default.yaml}")"
OUTPUT="$(realpath -m "${2:-$DEFAULT_OUTPUT}")"
mkdir -p "$OUTPUT"
python3 "$REPO_ROOT/control/generate_p4_params.py" --config "$CONFIG" --output "$OUTPUT/generated_params.p4"
# Replace the artifact only after a successful compilation.
p4c-bm2-ss --std p4-16 "${FLAGS[@]}" -I "$OUTPUT" --p4runtime-files "$OUTPUT/ptt_int.p4info.tmp.txtpb" \
  -o "$OUTPUT/ptt_int.json.tmp" "$REPO_ROOT/p4src/ptt_int.p4"
mv "$OUTPUT/ptt_int.p4info.tmp.txtpb" "$OUTPUT/ptt_int.p4info.txtpb"
mv "$OUTPUT/ptt_int.json.tmp" "$OUTPUT/ptt_int.json"
echo "Built $OUTPUT/ptt_int.json and $OUTPUT/ptt_int.p4info.txtpb"
