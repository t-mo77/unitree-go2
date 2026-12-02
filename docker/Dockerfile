# Shared image for `follow` (the UWB tracking page) and `sim` (fake Go2): go2-voice-ltl:dev
# (the tag name is kept so the commands keep working; rebuilding it here drops the voice page's tools,
# so the branch backup/main-with-voice-page needs its own `docker compose build`)
# Ubuntu 22.04 + ROS 2 Humble, like the PC Unitree recommends for a real Go2.
# Builds on arm64 (Apple Silicon Mac) and x86_64 (Linux PC).
FROM ros:humble-ros-base-jammy

SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ENV DEBIAN_FRONTEND=noninteractive

# Pinned versions (checked on 2026-11-04)
ARG UNITREE_ROS2_COMMIT=668d1ec5a05d1c38d3306bdca7d59f2ba3581a88

# ROS 2 / system packages
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ros-humble-rmw-cyclonedds-cpp \
        ros-humble-rosidl-generator-dds-idl \
        ros-humble-sensor-msgs-py \
        python3-pip \
        git \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# unitree_ros2 messages (unitree_api, unitree_go). On Humble the stock
# rmw_cyclonedds_cpp is used, so cyclonedds itself is not built (official steps).
RUN git clone https://github.com/unitreerobotics/unitree_ros2 /root/unitree_ros2 \
    && cd /root/unitree_ros2 \
    && git checkout "${UNITREE_ROS2_COMMIT}" \
    && cd cyclonedds_ws \
    && source /opt/ros/humble/setup.bash \
    && colcon build --packages-select unitree_api unitree_go \
    && rm -rf build log

# Python packages (pytest stays on 8.x: pytest 9 rejects the hook signature of
# ROS Humble's launch_testing plugin, which every pytest run loads).
# uvicorn[standard] brings the WebSocket of /ws/follow; httpx is for fastapi.testclient.
# faster-whisper and ctranslate2 (with PyAV) are speech to text (voice_ltl/stt.py) for the
# tracking page's voice commands (docs/follow_voice.md).
RUN pip3 install --no-cache-dir \
        numpy==1.26.4 \
        faster-whisper==1.2.1 \
        ctranslate2==4.8.5 \
        fastapi==0.162.0 \
        "uvicorn[standard]==0.54.0" \
        httpx==0.28.1 \
        pytest==8.4.2

# Our setup.sh replaces the upstream one (which is written for foxy + enp3s0)
COPY unitree_setup.sh /root/unitree_ros2/setup.sh

ENV PYTHONPATH=/work:/work/nl_control
WORKDIR /work

ENTRYPOINT ["bash", "-lc", "source ~/unitree_ros2/setup.sh && exec \"$@\"", "--"]
CMD ["bash"]
