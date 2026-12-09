"""Operacao anti-ban: autofreio, tetos, fila unica de requisicoes e jitter."""
import threading
from datetime import datetime, timedelta

import pytest

from app import limites
from app.models import Search
from app.settings_store import get_setting, set_setting

AGORA = datetime(2026, 8, 7, 12, 0, 0)


# --------------------------------------------------------------- autofreio


def test_sem_bloqueio_o_freio_esta_cheio(sf):
    with sf() as s:
        assert limites.fator_do_freio(s) == 100
        assert limites.freio_desde(s) is None
        assert limites.teto(s, limites.CHAVE_PAGINAS_DIA) == 5000
        assert limites.teto(s, limites.CHAVE_PAGINAS_HORA) == 400
        assert limites.teto(s, limites.CHAVE_DETALHES_DIA) == 2000


def test_bloqueio_corta_trinta_pontos_e_carimba(sf):
    with sf() as s:
        assert limites.registrar_bloqueio(s, AGORA) == 70
        s.commit()
    with sf() as s:
        assert limites.fator_do_freio(s) == 70
        assert limites.freio_desde(s) == AGORA
        # o teto efetivo encolhe junto, arredondado
        assert limites.teto(s, limites.CHAVE_PAGINAS_DIA) == 3500
        assert limites.teto(s, limites.CHAVE_PAGINAS_HORA) == 280


def test_dois_bloqueios_param_no_piso_de_quarenta(sf):
    with sf() as s:
        limites.registrar_bloqueio(s, AGORA)
        assert limites.registrar_bloqueio(s, AGORA) == 40
        assert limites.registrar_bloqueio(s, AGORA) == 40  # piso, nunca abaixo
        s.commit()
    with sf() as s:
        assert limites.fator_do_freio(s) == limites.PISO_DO_FREIO


def test_volta_so_depois_de_seis_horas_limpas(sf):
    with sf() as s:
        limites.registrar_bloqueio(s, AGORA)
        s.commit()
    with sf() as s:
        assert limites.relaxar_freio(s, AGORA + timedelta(hours=5, minutes=59)) is None
        assert limites.fator_do_freio(s) == 70
        assert limites.relaxar_freio(s, AGORA + timedelta(hours=6)) == 80
        s.commit()
    with sf() as s:
        # o carimbo anda com a volta: o proximo degrau conta desde agora
        assert limites.freio_desde(s) == AGORA + timedelta(hours=6)
        assert limites.relaxar_freio(s, AGORA + timedelta(hours=6)) is None


def test_freio_cheio_nao_escreve_nada(sf):
    with sf() as s:
        assert limites.relaxar_freio(s, AGORA) is None
        assert get_setting(s, limites.CHAVE_FATOR) == ""


def test_carimbo_no_futuro_da_a_janela_por_vencida(sf):
    """Banco restaurado de maquina adiantada nao pode travar o freio por dias."""
    with sf() as s:
        set_setting(s, limites.CHAVE_FATOR, "40")
        set_setting(s, limites.CHAVE_DESDE, (AGORA + timedelta(days=2)).isoformat())
        s.commit()
    with sf() as s:
        assert limites.relaxar_freio(s, AGORA) == 50


def test_carimbo_ilegivel_nao_derruba_o_freio(sf):
    with sf() as s:
        set_setting(s, limites.CHAVE_FATOR, "40")
        set_setting(s, limites.CHAVE_DESDE, "isto nao e uma data")
        s.commit()
    with sf() as s:
        assert limites.freio_desde(s) is None
        assert limites.relaxar_freio(s, AGORA) == 50


def test_freio_nunca_zera_o_teto(sf):
    with sf() as s:
        limites.definir_teto(s, limites.CHAVE_DETALHES_DIA, 10)
        set_setting(s, limites.CHAVE_FATOR, "40")
        s.commit()
    with sf() as s:
        # 10 * 40% = 4; e mesmo com um teto de 1 o freio devolveria 1, nunca 0
        assert limites.teto(s, limites.CHAVE_DETALHES_DIA) == 4
        assert limites._com_freio(1, 40) == 1


def test_tetos_do_painel_sao_aparados_nunca_recusados(sf):
    assert limites.aparar(limites.CHAVE_PAGINAS_DIA, 1) == 500
    assert limites.aparar(limites.CHAVE_PAGINAS_DIA, 999999) == 40000
    assert limites.aparar(limites.CHAVE_PAGINAS_HORA, 0) == 50
    assert limites.aparar(limites.CHAVE_DETALHES_DIA, 0) == 10
    assert limites.aparar(limites.CHAVE_DETALHES_DIA, 999999) == 2000
    with sf() as s:
        limites.definir_teto(s, limites.CHAVE_PAGINAS_HORA, 99999)
        s.commit()
    with sf() as s:
        assert limites.teto(s, limites.CHAVE_PAGINAS_HORA) == 2000


def test_teto_apagado_volta_ao_padrao_do_codigo(sf):
    with sf() as s:
        limites.definir_teto(s, limites.CHAVE_PAGINAS_DIA, 800)
        s.commit()
    with sf() as s:
        assert limites.teto(s, limites.CHAVE_PAGINAS_DIA) == 800
        limites.definir_teto(s, limites.CHAVE_PAGINAS_DIA, None)
        s.commit()
    with sf() as s:
        assert limites.teto(s, limites.CHAVE_PAGINAS_DIA) == 5000


def test_definir_teto_recusa_chave_desconhecida(sf):
    with sf() as s:
        with pytest.raises(KeyError):
            limites.definir_teto(s, "chave_inventada", 10)


def test_estado_freio_para_o_painel(sf):
    with sf() as s:
        estado = limites.estado_freio(s)
        assert estado["fator"] == 100
        assert estado["ativo"] is False
        assert estado["critico"] is False
        assert estado["proximo_degrau"] is None
        assert estado["teto_paginas_dia_configurado"] == 5000
    with sf() as s:
        limites.registrar_bloqueio(s, AGORA)
        limites.registrar_bloqueio(s, AGORA)
        s.commit()
    with sf() as s:
        estado = limites.estado_freio(s, agora=AGORA)
        assert (estado["fator"], estado["ativo"], estado["critico"]) == (40, True, True)
        assert estado["desde"] == AGORA.isoformat()
        # 6 degraus de 10 ate os 100: o primeiro em 6h, o ultimo em 36h
        assert estado["proximo_degrau"] == (AGORA + timedelta(hours=6)).isoformat()
        assert estado["teto_cheio_em"] == (AGORA + timedelta(hours=36)).isoformat()


# ------------------------------------------------------- consumo e sobra


def test_consumo_gasta_o_teto_do_dia_e_da_hora(sf):
    with sf() as s:
        assert limites.resta_paginas(s, AGORA) == 400  # o horario e o mais apertado
        limites.registrar_consumo(s, paginas=100, agora=AGORA)
        s.commit()
    with sf() as s:
        assert limites.resta_paginas(s, AGORA) == 300
        # uma hora depois a janela horaria zera, mas a diaria lembra
        assert limites.resta_paginas(s, AGORA + timedelta(hours=1)) == 400
        limites.definir_teto(s, limites.CHAVE_PAGINAS_DIA, 500)
        s.commit()
    with sf() as s:
        assert limites.resta_paginas(s, AGORA + timedelta(hours=1)) == 400
        limites.registrar_consumo(s, paginas=350, agora=AGORA + timedelta(hours=1))
        s.commit()
    with sf() as s:
        assert limites.resta_paginas(s, AGORA + timedelta(hours=1)) == 50


def test_consumo_de_detalhes_tem_balde_proprio(sf):
    with sf() as s:
        limites.registrar_consumo(s, paginas=10, detalhes=2000, agora=AGORA)
        s.commit()
    with sf() as s:
        assert limites.resta_detalhes(s, AGORA) == 0
        assert limites.resta_paginas(s, AGORA) == 390
        # o dia vira e os dois baldes voltam
        assert limites.resta_detalhes(s, AGORA + timedelta(days=1)) == 2000


def test_sobra_nunca_e_negativa(sf):
    with sf() as s:
        limites.registrar_consumo(s, paginas=99999, detalhes=99999, agora=AGORA)
        s.commit()
    with sf() as s:
        assert limites.resta_paginas(s, AGORA) == 0
        assert limites.resta_detalhes(s, AGORA) == 0


def test_o_freio_encolhe_a_sobra(sf):
    with sf() as s:
        limites.registrar_bloqueio(s, AGORA)  # fator 70
        s.commit()
    with sf() as s:
        assert limites.resta_paginas(s, AGORA) == 280
        assert limites.resta_detalhes(s, AGORA) == 1400


# --------------------------------------------------- bloqueio por busca


def test_escala_de_bloqueio_por_busca():
    assert limites.espera_do_bloqueio(0) == 300
    assert limites.espera_do_bloqueio(1) == 900
    assert limites.espera_do_bloqueio(2) == 3600
    assert limites.espera_do_bloqueio(9) == 3600  # nao passa do teto


def test_bloqueio_da_busca_sobe_de_nivel_e_a_varredura_limpa_zera():
    busca = Search(name="s", url="u", api_params="{}")
    limites.bloquear_busca(busca, AGORA)
    assert (busca.block_level, busca.blocked_until) == (
        1, AGORA + timedelta(seconds=300))
    limites.bloquear_busca(busca, AGORA)
    assert (busca.block_level, busca.blocked_until) == (
        2, AGORA + timedelta(seconds=900))
    assert limites.busca_bloqueada(busca, AGORA) is True
    assert limites.busca_bloqueada(busca, AGORA + timedelta(seconds=901)) is False
    limites.liberar_busca(busca)
    assert (busca.block_level, busca.blocked_until) == (0, None)
    assert limites.busca_bloqueada(busca, AGORA) is False


# ------------------------------------------------------------- jitter


def test_ruido_do_intervalo_e_deterministico_e_cabe_em_vinte_porcento():
    for search_id in range(1, 40):
        for hora in range(24):
            agora = AGORA.replace(hour=hora)
            ruido = limites.ruido_do_intervalo(search_id, agora)
            assert -0.2 <= ruido <= 0.2
            assert limites.ruido_do_intervalo(search_id, agora) == ruido


def test_ruido_muda_entre_buscas_e_entre_horas():
    por_busca = {limites.ruido_do_intervalo(i, AGORA) for i in range(1, 20)}
    assert len(por_busca) > 10  # buscas nao disparam alinhadas
    por_hora = {limites.ruido_do_intervalo(1, AGORA.replace(hour=h))
                for h in range(24)}
    assert len(por_hora) > 10
    # o ciclo e a hora: dentro dela o ruido nao se mexe
    assert (limites.ruido_do_intervalo(1, AGORA)
            == limites.ruido_do_intervalo(1, AGORA + timedelta(minutes=59)))


# -------------------------------------------------- fila unica (gate)


class _Relogio:
    """Relogio e sono injetados: o tempo anda quando alguem dorme, nao sozinho."""

    def __init__(self):
        self.t = 0.0
        self.dormidas = []

    def monotonic(self):
        return self.t

    def sleep(self, segundos):
        self.dormidas.append(round(segundos, 3))
        self.t += segundos


def _gate(relogio, minimo=2.0, maximo=4.0, ruido=min):
    return limites.RequestGate(minimo, maximo, clock=relogio.monotonic,
                               sleep=relogio.sleep, ruido=ruido)


def test_primeira_requisicao_nao_espera_e_a_seguinte_sim():
    relogio = _Relogio()
    gate = _gate(relogio)
    gate.wait()
    assert relogio.dormidas == []
    gate.wait()
    assert relogio.dormidas == [2.0]
    gate.wait()
    assert relogio.dormidas == [2.0, 2.0]


def test_espera_desconta_o_tempo_ja_passado():
    relogio = _Relogio()
    gate = _gate(relogio)
    gate.wait()
    relogio.t += 1.5   # a requisicao demorou 1,5 s
    gate.wait()
    assert relogio.dormidas == [0.5]
    relogio.t += 10.0  # demorou mais que o espacamento: nao dorme nada
    gate.wait()
    assert relogio.dormidas == [0.5]


def test_espacamento_sorteado_na_faixa_configurada():
    relogio = _Relogio()
    gate = _gate(relogio, ruido=lambda a, b: b)
    gate.wait()
    gate.wait()
    assert relogio.dormidas == [4.0]


def test_gate_soma_a_espera_so_da_thread_que_esperou():
    """O worker desconta do log de etapa lenta a espera DELE na fila; a da
    thread do painel nao entra na conta do worker."""
    relogio = _Relogio()
    gate = _gate(relogio)
    gate.wait()
    gate.wait()
    gate.wait()
    assert gate.espera_acumulada() == 4.0
    da_outra = []
    t = threading.Thread(target=lambda: da_outra.append(gate.espera_acumulada()))
    t.start()
    t.join(timeout=5)
    assert da_outra == [0.0]


def test_gate_serializa_worker_e_dashboard():
    """A fila e UNICA: duas threads nunca estao dentro do espacamento juntas."""
    inicio = threading.Barrier(5)
    primeira_entrou = threading.Event()
    liberar_primeira = threading.Event()
    trava_dos_contadores = threading.Lock()
    chamadas = 0
    dentro = 0
    maximo_dentro = 0

    def _dorme(_segundos):
        nonlocal chamadas, dentro, maximo_dentro
        with trava_dos_contadores:
            chamadas += 1
            dentro += 1
            maximo_dentro = max(maximo_dentro, dentro)
            primeira = chamadas == 1
        if primeira:
            primeira_entrou.set()
            assert liberar_primeira.wait(timeout=5)
        with trava_dos_contadores:
            dentro -= 1

    def _espera_em_conjunto():
        inicio.wait()
        gate.wait()

    gate = limites.RequestGate(
        0.05, 0.05, clock=lambda: 0.0, sleep=_dorme,
    )
    gate.wait()  # deixa todas as chamadas concorrentes precisando esperar
    threads = [threading.Thread(target=_espera_em_conjunto) for _ in range(4)]
    for t in threads:
        t.start()
    inicio.wait()
    assert primeira_entrou.wait(timeout=5)
    liberar_primeira.set()
    for t in threads:
        t.join(timeout=5)
    assert all(not t.is_alive() for t in threads)
    assert chamadas == 4
    assert maximo_dentro == 1


# ------------------------------------------- reserva para as incrementais


def test_reserva_de_paginas_acompanha_o_que_falta_da_hora():
    t0 = datetime(2026, 12, 9, 8, 0, 30)
    assert limites.reserva_para_incrementais([], t0) == 0
    assert limites.reserva_para_incrementais([5], t0) == 13
    assert limites.reserva_para_incrementais([5], datetime(2026, 12, 9, 8, 59)) == 2
    assert limites.reserva_para_incrementais([30, 5], t0) == 3 + 13