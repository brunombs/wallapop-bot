"""Texts that `static/app.js` shows, sent to the page already translated.

`t("...")` in the script must use one of these, word for word.
"""

from __future__ import annotations

from app.i18n import N_, _, formas

TEXTOS_JS = (
    N_('Este botão salva SÓ a seção "%(secao)s".'),
    N_("Estas outras seções têm alterações que NÃO serão salvas:"),
    N_("Continuar mesmo assim?"),
    N_("fechar %(nome)s"),
    N_("abrir %(nome)s"),
    N_("fechar"),
    N_("ver mais"),
    N_("anúncios de %(nome)s"),
    N_("Retomar"),
    N_("Pausar"),
    N_("Retomar %(nome)s"),
    N_("Pausar %(nome)s"),
    N_("algum valor está inválido"),
    N_("o servidor respondeu %(status)s"),
    N_("o nome não pode ficar vazio"),
    N_("o teto não pode ser negativo"),
    N_("a nota vai de 0 a 100"),
    N_("a margem vai de 0 a 100"),
    N_("o intervalo mínimo é 1 minuto"),
    N_("a queda mínima é 1%"),
    N_("não salvou: %(motivo)s"),
    N_("salvando…"),
    N_("salvo"),
    N_("não salvou: sem conexão com o servidor"),
    N_("%(vistas)s de %(num)s buscas"),
    N_("× Fechar"),
    N_("+ Nova busca"),
    N_("Pela URL, parece ser %(tipo)s. Confira o Nome e o Tipo de produto."),
    N_("● alterações não salvas"),
    N_("comentário removido"),
    N_("Carregando…"),
    N_("Não carregou. Feche e abra de novo, ou use o link:"),
    N_("Escreva o que deseja filtrar antes de traduzir."),
    N_("Traduzindo…"),
    N_("Filtros preenchidos. Confira os campos e salve."),
    N_("Mudar para tema claro"),
    N_("Mudar para tema escuro"),
)

# Plural pairs, extracted from the templates that pass them to `ngettext`.
PLURAIS_JS = (
    ("%(num)s busca", "%(num)s buscas"),
    ("Revisar, %(num)s alerta sem comentário", "Revisar, %(num)s alertas sem comentário"),
)


def textos_js() -> dict[str, str]:
    textos = {texto: _(texto) for texto in TEXTOS_JS}
    for singular, plural in PLURAIS_JS:
        textos[singular], textos[plural] = formas(singular, plural)
    return textos
