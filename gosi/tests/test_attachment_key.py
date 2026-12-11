"""2026-12-11: eminwon 계열 게시판은 한 글의 모든 첨부가 같은 주소(FileDown)에 POST 데이터만 달리 보내 받는다.
board_crawler 가 첨부를 주소만으로 캐시해 둘째 첨부부터 첫 첨부(공고문 hwpx)의 바이트를 다시 읽었다(2026-11-10 ~ 12-11).
청주 후기소하천 편입용지 조서·보령 대천방조제 세목조서·홍성 상송삼거리 용지조서 등이 PARSE_ERROR/UNSUPPORTED 로 빠졌다."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from core import board_crawler as BC  # noqa: E402


class _City:
    city = "시험시"
    regions = None


class AttachmentKeyTest(unittest.TestCase):
    URL = "https://eminwon.example.go.kr/emwp/jsp/ofr/FileDown.jsp"

    def test_same_url_different_post_data_are_different(self):
        a = {"url": self.URL, "name": "공고문.hwpx", "ext": "hwpx", "_dl_method": "POST", "_dl_data": {"file": "a"}}
        b = {"url": self.URL, "name": "토지조서.xlsx", "ext": "xlsx", "_dl_method": "POST", "_dl_data": {"file": "b"}}
        self.assertNotEqual(BC.attachment_key(a), BC.attachment_key(b))

    def test_same_attachment_same_key(self):
        a = {"url": self.URL, "name": "x.xlsx", "_dl_data": {"b": 1, "a": 2}}
        b = {"url": self.URL, "name": "x.xlsx", "_dl_data": {"a": 2, "b": 1}}
        self.assertEqual(BC.attachment_key(a), BC.attachment_key(b))

    def test_each_attachment_downloaded_separately(self):
        """문맥 읽기(xlsx 가 있으면 공고문을 먼저 받음)와 본 처리가 첨부마다 제 바이트를 받는지."""
        got = {}

        class Adapter:
            HEADERS = {}

            @staticmethod
            def download_attachment(session, att):
                got.setdefault(att["_dl_data"]["file"], 0)
                got[att["_dl_data"]["file"]] += 1
                return f"bytes-of-{att['_dl_data']['file']}".encode()

        seen = []
        orig = BC.jose_extractor.extract_from_attachment
        def fake_extract(data, ext, name, *a, **k):
            seen.append((name, data))
            k["report"].update({"code": "NO_PARCELS", "table_rows": 0, "text_rows": 0, "ai_rows": 0, "detail": ""})
            return []
        BC.jose_extractor.extract_from_attachment = fake_extract
        orig_ctx = BC.jose_extractor.context_text_of
        BC.jose_extractor.context_text_of = lambda ext, data: ""
        try:
            city = _City()
            city.regions = object()
            atts = [{"url": self.URL, "name": "공고문.hwpx", "ext": "hwpx", "_dl_method": "POST", "_dl_data": {"file": "a"}},
                    {"url": self.URL, "name": "토지조서.xlsx", "ext": "xlsx", "_dl_method": "POST", "_dl_data": {"file": "b"}}]
            BC.download_jose_rows(None, Adapter, atts, "보상계획 공고", "2026-12-11", city, "", [])
        finally:
            BC.jose_extractor.extract_from_attachment = orig
            BC.jose_extractor.context_text_of = orig_ctx
        self.assertEqual(dict(seen), {"공고문.hwpx": b"bytes-of-a", "토지조서.xlsx": b"bytes-of-b"})
        self.assertEqual(got, {"a": 1, "b": 1})  # 문맥 읽기와 본 처리에서 두 번 받지 않는다


if __name__ == "__main__":
    unittest.main()
