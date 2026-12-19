import unittest
import crawler


class ExtractRawPdfUrl(unittest.TestCase):
    def test_encoded_path_is_decoded(self):
        dp = "/viewer?x=1&file=%2Finc%2Ffile.php%2FFILE%2FCA%2FDA%2F1712%2FDA-1.pdf"
        self.assertEqual(crawler.extract_raw_pdf_url(dp),
                         crawler.SITE_BASE + "/inc/file.php/FILE/CA/DA/1712/DA-1.pdf")

    def test_plain_path_kept(self):
        dp = "/viewer?file=/inc/file.php/FILE/a.pdf"
        self.assertEqual(crawler.extract_raw_pdf_url(dp),
                         crawler.SITE_BASE + "/inc/file.php/FILE/a.pdf")

    def test_no_file_param(self):
        self.assertIsNone(crawler.extract_raw_pdf_url("/viewer?x=1"))


if __name__ == "__main__":
    unittest.main()
