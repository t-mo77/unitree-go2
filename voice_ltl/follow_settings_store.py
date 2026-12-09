"""追尾画面で保存した初期値。実機とシミュレーションで保存先を分ける。"""

import fcntl
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


def follow_settings_path(env, simulating, root):
    kind = "real" if not simulating else "gazebo" if env.get("SIM_KIND") == "gazebo" else "fake"
    profile = env.get("FOLLOW_SETTINGS_PROFILE", "").strip()
    if profile and not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", profile):
        raise ValueError("FOLLOW_SETTINGS_PROFILE は英数字・ハイフン・下線で40文字以内にしてください")
    name = f"{kind}-{profile}" if profile else kind
    return root / ".follow-settings" / f"{name}.json"


class FollowSettingsStore:
    def __init__(self, path: Path):
        self.path = path

    def read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError as exc:
            raise OSError(f"設定ファイルを読み込めません: {self.path}") from exc
        if not isinstance(data, dict):
            raise OSError(f"設定ファイルがオブジェクトではありません: {self.path}")
        return data

    def save(self, section, settings):
        self.path.parent.mkdir(exist_ok=True)
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self.read()
            data[section] = settings
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False) as file:
                temporary = Path(file.name)
                try:
                    json.dump(data, file, ensure_ascii=False, indent=2, allow_nan=False)
                    file.write("\n")
                    file.flush()
                    os.fsync(file.fileno())
                    os.replace(temporary, self.path)
                except ValueError as exc:
                    raise OSError(f"設定を JSON に変換できません: {self.path}") from exc
                finally:
                    temporary.unlink(missing_ok=True)
