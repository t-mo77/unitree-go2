"""Go2 のスピーカーから声が出るかを確かめる道具（班の PC で、追従の見守りより先に試す）。

    python3 -m voice_ltl.say_check [are_you_ok|notified]
    docker compose -f compose.robot.yaml run --rm --no-deps app python3 -m voice_ltl.say_check

Go2 に返事の code を 1 行ずつ出す。すべて 0 なら終了コード 0。声が聞こえたかは、耳で確かめる。
"""
import argparse
import os
import sys
import time

from voice_ltl.go2_speaker import SOUND_NAMES, Go2Speaker, load_sounds
from voice_ltl.follow_fall import go2_speaker_transport

RESPONSE_WAIT_S = 2.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m voice_ltl.say_check",
                                     description="Go2 のスピーカーに声のファイルを送り、返事を出す")
    parser.add_argument("name", nargs="?", default="are_you_ok", choices=SOUND_NAMES)
    args = parser.parse_args(argv)

    if go2_speaker_transport(os.environ) == "webrtc":
        from voice_ltl.go2_webrtc_speaker import Go2WebRTCSpeaker
        try:
            speaker = Go2WebRTCSpeaker(os.environ)
        except ValueError as exc:
            print(exc, flush=True)
            return 1
        try:
            speaker.say(args.name)
            if not speaker.wait(45):
                print("WebRTC 音声を送り終わりませんでした。", flush=True)
                return 1
            if speaker.last_error:
                print(speaker.last_error, flush=True)
                return 1
            print("Go2 に WebRTC で音声の末尾まで送信しました。", flush=True)
            return 0
        finally:
            speaker.close()

    import rclpy
    rclpy.init()
    speaker = None
    try:
        speaker = Go2Speaker(load_sounds())
        speaker.say(args.name)
        finished = speaker.wait(60)
        time.sleep(RESPONSE_WAIT_S)          # 最後の返事を待つ
        for api_id, code in speaker.codes:
            print(f"api {api_id}\tcode {code}", flush=True)
        if not finished:
            print("送り終わりませんでした", flush=True)
            return 1
        if speaker.last_error:
            print(speaker.last_error, flush=True)
            return 1
        if not speaker.codes:
            print("Go2 から返事がありません（/api/audiohub/response）", flush=True)
            return 1
        return 0 if all(code == 0 for _, code in speaker.codes) else 1
    finally:
        if speaker is not None:
            speaker.close()
        rclpy.try_shutdown()


if __name__ == "__main__":
    sys.exit(main())
