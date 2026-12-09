import unittest

from app.products.iphone import _text_flags
from app.products.senales_es import GRAVE_RX


class TestNegacaoImei(unittest.TestCase):
    def test_imei_nao_reportado_nao_vira_flag_de_bloqueio(self):
        for texto in ("IMEI no reportado", "libre, no reportado"):
            with self.subTest(texto=texto):
                self.assertNotIn("imei_bloqueado", _text_flags(texto))


class TestRobadYBloqueo(unittest.TestCase):
    """A4 (09/12/2026): `robad` pegava "probado"; `reportad` solto pegava aviso
    de golpe; "sin bloqueo de activacion" e argumento de venda."""

    def test_probado_e_comprobado_nao_sao_robo(self):
        for texto in ("Revisado y probado por nuestros técnicos", "comprobado"):
            with self.subTest(texto=texto):
                self.assertNotIn("imei_bloqueado", _text_flags(texto.lower()))
                self.assertIsNone(GRAVE_RX.search(texto.lower()))

    def test_sin_bloqueo_de_activacion_nao_e_icloud(self):
        for texto in ("Sin bloqueo de activación",
                      "no tendrá bloqueo de activación"):
            with self.subTest(texto=texto):
                self.assertNotIn("icloud_bloqueado", _text_flags(texto.lower()))
        # O GRAVE_RX so tem a guarda do "sin" (sem janela de negacao).
        self.assertIsNone(GRAVE_RX.search("sin bloqueo de activación"))

    def test_reportado_solto_nao_e_imei(self):
        texto = "si no pagas serás bloqueado y reportado"
        self.assertNotIn("imei_bloqueado", _text_flags(texto))
        self.assertIsNone(GRAVE_RX.search(texto))

    def test_ainda_pega_o_que_e_grave(self):
        for texto in ("Móvil robado", "IMEI reportado", "el móvil está reportado"):
            with self.subTest(texto=texto):
                self.assertIn("imei_bloqueado", _text_flags(texto.lower()))
                self.assertIsNotNone(GRAVE_RX.search(texto.lower()))
        texto = "tiene bloqueo de activación"
        self.assertIn("icloud_bloqueado", _text_flags(texto))
        self.assertIsNotNone(GRAVE_RX.search(texto))


if __name__ == "__main__":
    unittest.main()


class TestCorpusReal10122026(unittest.TestCase):
    def test_linterna_nao_e_aparelho_que_nao_liga(self):
        self.assertNotIn("no_enciende", _text_flags("fallo en la linterna, que no enciende"))
        self.assertIsNone(GRAVE_RX.search("el fallo esta en la linterna, que no enciende"))
        self.assertIn("no_enciende", _text_flags("el movil no enciende"))

    def test_nunca_se_ha_mojado(self):
        for t in ("nunca se a mojado", "nunca se ha mojado"):
            self.assertNotIn("mojado", _text_flags(t))
            self.assertIsNone(GRAVE_RX.search(t))
        self.assertIn("mojado", _text_flags("se ha mojado"))

    def test_cristal_de_atras_e_da_camera(self):
        self.assertIn("trasera_rota", _text_flags(
            "la parte de atrás que el cristal lo tiene algo agrietado"))
        flags = _text_flags("el cristal de una cámara un poco roto")
        self.assertNotIn("pantalla_rota", flags)
        self.assertIn("pantalla_rota", _text_flags("cristal roto"))

    def test_ni_conta_como_negacao(self):
        self.assertNotIn("pantalla_rota", _text_flags("sin rasguño ni pantalla rota"))
        self.assertIn("pantalla_rota", _text_flags("pantalla rota"))
