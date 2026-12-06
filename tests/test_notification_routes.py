from src.notification_dispatcher import NotificationDispatcher, configure_notification_routes


def test_only_bilibili_monitor_route_can_publish_to_bilibili():
    class Publisher:
        enabled = True

        def __init__(self, name):
            self.channel_name = name
            self.messages = []

        def enqueue(self, title, text, images):
            self.messages.append(text)
            return True

    bilibili, wechat = Publisher('B站'), Publisher('微信')
    general, bilibili_updates = NotificationDispatcher(), NotificationDispatcher()
    configure_notification_routes(general, bilibili_updates, bilibili, wechat)

    assert general.enqueue('', '直播与抖音通知') == 1
    assert bilibili_updates.enqueue('', 'B站动态监控通知') == 2
    assert bilibili.messages == ['B站动态监控通知']
    assert wechat.messages == ['直播与抖音通知', 'B站动态监控通知']
