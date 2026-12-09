"""家族への連絡の窓口。今はモック（MockNotifier）だけ：送ったつもりでログに 1 行出し、画面用に覚える。

本物の手段（LINE・メール・Discord など）を足すときの約束：
- Notifier（send(alert)）を実装したクラスを足し、env.txt の設定で選ぶ（server.py の _serve で作る）。
- トークン・パスワードなどの鍵は env.txt に書く（git に入らない）。あわせて、llm.py の
  _CLAUDE_SECRETS・_CODEX_SECRETS（Claude と Codex の CLI に渡さない環境変数の頭）にも足す。
- 写真（alert.image）はログに出さない。送れない手段なら、説明の文だけを送る。
"""
import logging
import time
from dataclasses import dataclass, field
from typing import Protocol

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Alert:
    at: float              # time.time() の時刻
    description: str       # AI の状況説明（日本語 1〜2 文）
    likelihood: float      # 倒れている見込み（0〜1）
    image: bytes = field(repr=False)   # repr に画像を出さない（ログに混ざらないように）
    content_type: str


class Notifier(Protocol):
    def send(self, alert: Alert) -> None: ...


class MockNotifier:
    """メールを送るタイミングをログに出し、sent に覚える。"""

    def __init__(self):
        self.sent: list[Alert] = []

    def send(self, alert: Alert) -> None:
        self.sent.append(alert)
        at = time.strftime("%H:%M:%S", time.localtime(alert.at))
        log.info("%s ここで家族にメールを送ります（モック）: %s（見込み %.2f）",
                 at, alert.description, alert.likelihood)
