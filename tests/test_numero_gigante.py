"""O LLM as vezes devolve um numero absurdo. Em 27/11/2026 isso quebrava a
derivacao do anuncio com `OverflowError: int too large to convert to float`."""
import pytest

from app.products import ipad, iphone, macbook, rayban, watch


@pytest.mark.parametrize("modulo", [iphone, ipad, macbook, rayban, watch])
@pytest.mark.parametrize("valor", [10 ** 400, "1e400", float("inf")])
def test_numero_gigante_vira_desconhecido(modulo, valor):
    assert modulo._to_int(valor) is None
