import unittest

from app.products.iphone import _text_flags


class TestNegacaoImei(unittest.TestCase):
    def test_imei_nao_reportado_nao_vira_flag_de_bloqueio(self):
        for texto in ("IMEI no reportado", "libre, no reportado"):
            with self.subTest(texto=texto):
                self.assertNotIn("imei_bloqueado", _text_flags(texto))


if __name__ == "__main__":
    unittest.main()
