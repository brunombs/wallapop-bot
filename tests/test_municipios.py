import pytest

from app import municipios

LINHAS = """nome,provincia,lat,lon
Cáceres,Cáceres,39.4765,-6.3722
Alboloduy,Cáceres,37.0333,-2.6167
Villanueva,Córdoba,38.3294,-4.6213
Villanueva,Sevilla,37.0000,-5.5000
La Villa,Madrid,40.1000,-3.1000
Madrid,Madrid,40.4168,-3.7038
Gasteiz / Vitoria,Álava,42.8500,-2.6727
"""


@pytest.fixture
def lista(tmp_path, monkeypatch):
    csv = tmp_path / "municipios.csv"
    csv.write_text(LINHAS, encoding="utf-8")
    monkeypatch.setattr(municipios, "CAMINHO", csv)
    municipios.todos.cache_clear()
    yield
    municipios.todos.cache_clear()


def _rotulos(texto):
    return [m.rotulo for m in municipios.buscar(texto)]


@pytest.mark.parametrize("texto", ["caceres", "CÁCERES", "  Cácer "])
def test_busca_ignora_acento_caixa_e_espaco(lista, texto):
    assert _rotulos(texto)[0] == "Cáceres (Cáceres)"


def test_provincia_so_conta_com_o_rotulo(lista):
    assert _rotulos("cacer") == ["Cáceres (Cáceres)"]
    assert _rotulos("villanueva (sev") == ["Villanueva (Sevilla)"]


def test_prefixo_vem_antes_de_trecho(lista):
    assert _rotulos("villa") == [
        "Villanueva (Córdoba)",
        "Villanueva (Sevilla)",
        "La Villa (Madrid)",
    ]


@pytest.mark.parametrize("texto", ["", "   ", "xyz"])
def test_busca_sem_resultado(lista, texto):
    assert municipios.buscar(texto) == []


def test_por_nome_distingue_homonimos_pela_provincia(lista):
    assert municipios.por_nome("villanueva", "sevilla").lat == 37.0
    assert municipios.por_nome("villanueva") is None
    assert municipios.por_nome("caceres").nome == "Cáceres"


@pytest.mark.parametrize(
    "texto, rotulo",
    [
        ("Villanueva (Córdoba)", "Villanueva (Córdoba)"),
        ("madrid", "Madrid (Madrid)"),
        ("Villanueva", None),
        ("Nada (Madrid)", None),
        ("", None),
    ],
)
def test_por_rotulo(lista, texto, rotulo):
    achado = municipios.por_rotulo(texto)
    assert (achado.rotulo if achado else None) == rotulo


@pytest.mark.parametrize("texto", ["vitoria", "Gasteiz", "Gasteiz / Vitoria (Álava)"])
def test_nome_em_dois_idiomas_vale_por_qualquer_um(lista, texto):
    assert municipios.por_rotulo(texto).provincia == "Álava"


def test_lista_do_projeto_cobre_a_espanha():
    municipios.todos.cache_clear()
    todos = municipios.todos()
    assert 8000 < len(todos) < 8400
    assert len({m.provincia for m in todos}) == 52
    assert len({m.rotulo for m in todos}) == len(todos)
    assert abs(municipios.por_nome("Madrid", "Madrid").lat - 40.42) < 0.1
    assert abs(municipios.por_nome("Cáceres", "Cáceres").lon + 6.37) < 0.1
