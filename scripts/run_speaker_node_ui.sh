#!/usr/bin/env bash
set -euo pipefail

if ! command -v ros2 >/dev/null; then
  for setup in /opt/ros/humble/setup.bash /opt/ros/jazzy/setup.bash /opt/ros/*/setup.bash; do
    if [[ -f "$setup" ]]; then
      set +u
      source "$setup"
      set -u
      break
    fi
  done
fi

if ! command -v ros2 >/dev/null || ! command -v colcon >/dev/null; then
  echo "VOICE_DETECT_STATUS 找不到 ROS 2 或 colcon。可先使用假資料或 WAV 回放。"
  exit 1
fi

export VOICE_DETECT_CONFIG="$1"
export ROS_DOMAIN_ID="$2"

# Own the whole process group. EOF on the Windows pipe also stops the node.
setsid bash -c '
  set -e
  echo "VOICE_DETECT_STATUS 正在建置 ROS 2 node"
  colcon build --base-paths ros2 --build-base runs/ros_build --install-base runs/ros_install
  echo "VOICE_DETECT_STATUS ROS 2 node 已建置，正在啟動"
  exec bash scripts/run_speaker_node.sh -p workbench_preview:=true
' &
node=$!
exec 3<&0
(
  IFS= read -r _ <&3 || true
  kill -TERM -- "-$node" 2>/dev/null || kill -TERM "$node" 2>/dev/null || exit 0
  sleep 5
  kill -KILL -- "-$node" 2>/dev/null || true
) &
watcher=$!
result=0
wait "$node" || result=$?
kill "$watcher" 2>/dev/null || true
wait "$watcher" 2>/dev/null || true
exit "$result"
