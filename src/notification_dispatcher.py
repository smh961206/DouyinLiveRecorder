"""将同一份已生成通知交给各渠道，各渠道自行排队和发布。"""

from loguru import logger as log


class NotificationDispatcher:
    def __init__(self):
        self.publishers = []

    def enqueue(self, title: str, text: str = '', images=(), *, files=(), on_result=None,
                on_queued=None, idempotency_key: str | None = None) -> int:
        assets = tuple(images)
        documents = tuple(files)
        accepted = 0
        for publisher in self.publishers:
            if not getattr(publisher, 'enabled', True):
                continue
            try:
                extra = {'on_result': on_result} if on_result and getattr(publisher, 'supports_result_callback', False) else {}
                if idempotency_key and getattr(publisher, 'supports_idempotency_key', False):
                    extra['idempotency_key'] = idempotency_key
                if getattr(publisher, 'supports_files', False) is True:
                    result = publisher.enqueue(title, text, assets, files=documents, **extra)
                else:
                    result = publisher.enqueue(title, text, assets, **extra)
                if result is not False:
                    accepted += 1
                    if on_queued:
                        on_queued(getattr(publisher, 'channel_name', '通知渠道'), result)
            except Exception:
                # 不输出第三方异常，避免响应中的凭证进入日志。
                log.warning('通知渠道入队失败，其他渠道与录制转录继续')
        return accepted


def configure_notification_routes(general: NotificationDispatcher,
                                  bilibili_updates: NotificationDispatcher,
                                  bilibili_publisher, wechat_publisher) -> None:
    """Keep Bilibili publishing exclusive to its creator update monitor."""
    general.publishers[:] = [wechat_publisher]
    bilibili_updates.publishers[:] = [bilibili_publisher, wechat_publisher]
