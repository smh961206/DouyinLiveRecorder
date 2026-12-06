"""B站明确拒绝、结果不明与图片上传失败应保持不同回执。"""

import requests

from src.bilibili_publisher import BilibiliDynamicPublisher, BilibiliUploadFailed


class Response:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def json(self):
        return self.payload


def publisher_with_responses(responses):
    publisher = BilibiliDynamicPublisher('bili_jct=csrf; DedeUserID=123')
    calls = []

    def post(*args, **kwargs):
        calls.append((args, kwargs))
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    publisher.session.post = post
    publisher.min_publish_interval_seconds = 0
    return publisher, calls


def test_rejected_dynamic_is_failure_without_resend():
    publisher, calls = publisher_with_responses([Response({'code': -101})])
    results = []
    publisher.queue.put({'text': '正文', 'images': [], 'on_result': lambda *args: results.append(args)})
    publisher.queue.put(None)
    publisher._worker()
    assert len(calls) == 1
    assert results == [('失败', 'B站接口明确拒绝（接口 code=-101）')]


def test_http_client_rejection_is_failure_without_resend():
    publisher, calls = publisher_with_responses([Response({}, status=403)])
    results = []
    publisher.queue.put({'text': '正文', 'images': [], 'on_result': lambda *args: results.append(args)})
    publisher.queue.put(None)
    publisher._worker()
    assert len(calls) == 1
    assert results == [('失败', 'B站接口明确拒绝（HTTP 403）')]


def test_ambiguous_dynamic_is_not_retried():
    publisher, calls = publisher_with_responses([requests.Timeout('contains secret')])
    results = []
    publisher.queue.put({'text': '正文', 'images': [], 'on_result': lambda *args: results.append(args)})
    publisher.queue.put(None)
    publisher._worker()
    assert len(calls) == 1
    assert results == [('待核对', 'B站发送结果无法确认（请求超时），请先在平台核对')]


def test_upload_rejection_has_safe_category_and_does_not_retry(tmp_path):
    publisher, calls = publisher_with_responses([Response({'code': -101, 'message': 'secret'})])
    image = tmp_path / 'picture.png'
    image.write_bytes(b'image')
    try:
        publisher._upload_image(str(image))
    except BilibiliUploadFailed as error:
        assert error.category == '接口 code=-101'
        assert 'secret' not in str(error)
    else:
        raise AssertionError('Expected upload failure')
    assert len(calls) == 1
