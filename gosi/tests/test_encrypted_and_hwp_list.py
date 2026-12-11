"""2026-12-11: 암호 걸린 엑셀(파일명의 pw=…)과 구버전 .hwp 보상계획 공고문의 '소재지 + 지번 나열 + 총 N필지'(규칙 C).
- 한국부동산원 '수영강 회동지구 하천환경정비사업'(2026-12-10) 첨부 '공고 목록(pw=1) 수영강.xlsx' 가 암호 엑셀이라 0필지였다.
  사용자 규칙: 파일명에 pw 관련 숫자가 있으면 그것이 암호다.
- 인천도시공사 '푸른송도배수지 2단계 건설공사 보상계획'(2026-12-09) 첨부가 구버전 .hwp 하나뿐이라 고시공고 수집이 건너뛰었고,
  본문 '인천광역시 연수구 동춘동 559-11 … 산70-4 [ 총10필지 ]' 를 읽는 규칙이 없었다.
실행: gosi 폴더에서 `python -m unittest tests.test_encrypted_and_hwp_list -v`"""
import io
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from core import jose_extractor as J  # noqa: E402
from core.board_crawler import JOSE_SUPPORTED_EXT  # noqa: E402
from core.jose_extractor import Regions  # noqa: E402


def _encrypted_xlsx(password):
    import openpyxl
    from msoffcrypto.format.ooxml import OOXMLFile
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["대분류", "소재지", "지번", "지목", "편입면적"])
    ws.append(["토지", "부산광역시 금정구 회동동", "517-118", "주유소용지", 17])
    plain = io.BytesIO()
    wb.save(plain)
    plain.seek(0)
    out = io.BytesIO()
    OOXMLFile(plain).encrypt(password, out)
    return out.getvalue()


class FilenamePasswordTest(unittest.TestCase):
    def test_passwords_from_filename(self):
        self.assertEqual(J.filename_passwords("붙임2. 공고 목록(pw=1) 수영강.xlsx"), ["1"])
        self.assertEqual(J.filename_passwords("토지조서(비번 1111).xlsx"), ["1111"])
        self.assertEqual(J.filename_passwords("조서_암호0000.xlsx"), ["0000"])
        self.assertEqual(J.filename_passwords("토지조서 PW:1234.xlsx"), ["1234"])
        self.assertEqual(J.filename_passwords("토지조서.xlsx"), [])


class EncryptedXlsxTest(unittest.TestCase):
    REG = Regions(sido_name="대구광역시", sigun_name="동구", nationwide=True)

    @classmethod
    def setUpClass(cls):
        try:
            import msoffcrypto  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("msoffcrypto-tool 없음")
        cls.data = _encrypted_xlsx("1")

    def test_decrypt_with_filename_password(self):
        rep = {}
        rows = J.extract_from_attachment(self.data, "xlsx", "공고 목록(pw=1) 수영강.xlsx", "수영강 회동지구 하천환경정비사업",
                                         self.REG, report=rep)
        self.assertEqual(rep["code"], "OK")
        self.assertEqual([r["jibun"] for r in rows], ["517-118"])

    def test_no_password_in_filename_is_reported(self):
        rep = {}
        rows = J.extract_from_attachment(self.data, "xlsx", "공고 목록 수영강.xlsx", "수영강", self.REG, report=rep)
        self.assertEqual(rows, [])
        self.assertEqual(rep["code"], "ENCRYPTED")

    def test_wrong_password_is_reported(self):
        rep = {}
        rows = J.extract_from_attachment(self.data, "xlsx", "공고 목록(pw=9) 수영강.xlsx", "수영강", self.REG, report=rep)
        self.assertEqual(rows, [])
        self.assertEqual(rep["code"], "ENCRYPTED")

    def test_plain_xlsx_untouched(self):
        data = b"PK\x03\x04 not encrypted"
        self.assertEqual(J.decrypt_office_file(data, "xlsx", "x(pw=1).xlsx"), (data, ""))


class ListWithTotalRuleTest(unittest.TestCase):
    REG = Regions(sido_name="인천광역시", sigun_name="연수구")
    TEXT = ("2. 보상대상 및 열람 내용\n구분\n소 재 지\n토지\n인천광역시 연수구 동춘동\n559-11\n559-49\n559-50\n산65-2\n"
            "산65-9\n산65-28\n산65-29\n산68-7\n산70-3\n산70-4\n[ 총10필지 ]\n물건\n위 토지에 소재한 물건과 권리관계 등 일체")

    def test_reads_listed_lots_when_count_matches(self):
        rows = self.REG.rows_from_text(self.TEXT)
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0]["sojaeji"], "인천광역시 연수구 동춘동")
        self.assertEqual(rows[0]["jibun_incl"], "559-11")
        self.assertEqual(rows[-1]["jibun_incl"], "산70-4")

    def test_count_mismatch_is_ignored(self):
        self.assertEqual(self.REG.rows_from_text(self.TEXT.replace("총10필지", "총12필지")), [])

    def test_comma_separated_list(self):
        rows = self.REG.rows_from_text("편입토지: 인천광역시 연수구 동춘동 559-11, 559-49, 산65-2 (총 3필지)")
        self.assertEqual([r["jibun_incl"] for r in rows], ["559-11", "559-49", "산65-2"])

    def test_board_crawler_passes_legacy_hwp(self):
        self.assertIn("hwp", JOSE_SUPPORTED_EXT)


if __name__ == "__main__":
    unittest.main()
