"""지적재조사·지적확정조서 문서는 추출하지 않는다(사용자 지시 2026-11-28, 청주시보 서원구 공고 제2026-785호 지적확정조서 pdf)."""
import io
import os
import sys
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from core import gazette_extractor as GX  # noqa: E402
from core import jose_extractor as JX  # noqa: E402
import run_gazette as RG  # noqa: E402


class CadastralNameTest(unittest.TestCase):
    def test_names(self):
        for n in ("3. 서원구 공고 제2026-785호_지적확정조서(시등지구).pdf", "지 적 확 정 조 서.hwp", "지적재조사 사업지구 고시.pdf"):
            self.assertTrue(JX.is_cadastral_resurvey(n), n)
        for n in ("1. 청주시 고시 제2026-570호_지형도면고시(변경)도.pdf", "토지조서.xlsx", "", None):
            self.assertFalse(JX.is_cadastral_resurvey(n), n)

    def test_title_blacklist_covers_both(self):
        self.assertTrue(GX.is_blacklisted_title("서원구 공고 제2026-785호 지적확정조서 열람"))
        self.assertTrue(GX.is_blacklisted_title("지적 재조사지구 지정 고시"))
        self.assertFalse(GX.is_blacklisted_title("토지출입 및 보상계획 열람 공고"))

    def test_gosigongo_attachment_is_skipped_by_filename(self):
        rep = {}
        out = JX.extract_from_attachment(b"%PDF-1.4", "pdf", "서원구 공고 제2026-785호_지적확정조서(시등지구).pdf", "청주시보", None, report=rep)
        self.assertEqual(out, [])
        self.assertEqual(rep["code"], "CADASTRAL")


class ZipMemberTest(unittest.TestCase):
    def test_zip_member_with_cadastral_name_is_not_read(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("1. 위치도.pdf", "KEEP " + "가" * 300)
            z.writestr("3. 서원구 공고 제2026-785호_지적확정조서(시동지구).pdf", "DROP " + "나" * 300)
        zbytes = buf.getvalue()
        old = (RG.download, GX.sniff_kind, GX.document_text)
        RG.download = lambda session, url, referer=None: (zbytes, None)
        GX.sniff_kind = lambda d: "zip" if d[:2] == b"PK" else "pdf"
        GX.document_text = lambda d, k=None: d.decode("utf-8", "ignore")
        try:
            stat = {"preview": 0, "ocr": 0, "hwp_only": 0, "unknown": 0, "dl_fail": 0, "image_pdf": 0}
            text = RG.read_attachment_text(None, {"url": "x", "name": "첨부서류.zip"}, "ref", set(), stat)
        finally:
            RG.download, GX.sniff_kind, GX.document_text = old
        self.assertIn("KEEP", text)
        self.assertNotIn("DROP", text)


if __name__ == "__main__":
    unittest.main()
