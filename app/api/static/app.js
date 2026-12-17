// Small panel behaviours, no framework. Every page also works without JS.
var TOKEN = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

// Texts come translated in #textos (see app/i18n_js.py); the key is the source text.
var TEXTOS = JSON.parse((document.getElementById("textos") || {}).textContent || "{}");
function t(texto, valores) {
  return (TEXTOS[texto] || texto).replace(/%\((\w+)\)s/g, function (_, nome) { return valores[nome]; });
}

(function () {
  "use strict";

  // Inline handlers are blocked by the CSP, so confirmations are declared as data.
  document.addEventListener("submit", function (ev) {
    var pergunta = ev.target.getAttribute("data-confirm");
    if (pergunta && !window.confirm(pergunta)) ev.preventDefault();
  });

  // Flash message: auto-hide and drop ?msg= from the URL so a reload does not repeat it.
  var flash = document.querySelector(".flash");
  if (flash) {
    var fechar = flash.querySelector(".fechar");
    if (fechar) fechar.addEventListener("click", function () { flash.remove(); });
    if (window.history && window.location.search.indexOf("msg=") !== -1) {
      var url = new URL(window.location.href);
      url.searchParams.delete("msg");
      url.searchParams.delete("erro");
      url.searchParams.delete("ver");
      window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    }
  }

  // Each <form data-secao> tracks its own unsaved changes and asks before
  // submitting while another section has unsaved edits.
  function valorDe(campo) {
    if (campo.type === "checkbox" || campo.type === "radio") return campo.checked ? "1" : "0";
    return campo.value;
  }

  var secoes = Array.prototype.slice.call(document.querySelectorAll("form[data-secao]"));
  secoes.forEach(function (form) {
    var campos = Array.prototype.slice.call(form.querySelectorAll("input, textarea, select"))
      .filter(function (c) { return c.name && c.type !== "hidden"; });
    campos.forEach(function (c) { c.dataset.inicial = valorDe(c); });
    var card = form.closest(".card, .busca, .item") || form;
    function atualizar() {
      var sujo = campos.some(function (c) { return valorDe(c) !== c.dataset.inicial; });
      card.classList.toggle("sujo", sujo);
      form.dataset.sujo = sujo ? "1" : "";
    }
    form.addEventListener("input", atualizar);
    form.addEventListener("change", atualizar);
    form.addEventListener("submit", function (ev) {
      var outras = secoes.filter(function (f) { return f !== form && f.dataset.sujo; })
        .map(function (f) { return "- " + f.dataset.secao; });
      if (outras.length) {
        var ok = window.confirm(
          t("Este botão salva SÓ a seção \"%(secao)s\".", { secao: form.dataset.secao }) + "\n\n" +
          t("Estas outras seções têm alterações que NÃO serão salvas:") + "\n" +
          outras.join("\n") + "\n\n" + t("Continuar mesmo assim?"));
        if (!ok) { ev.preventDefault(); return; }
      }
      form.dataset.enviando = "1";
    });
  });

  window.addEventListener("beforeunload", function (ev) {
    var pendente = secoes.some(function (f) { return f.dataset.sujo && !f.dataset.enviando; });
    if (pendente) { ev.preventDefault(); ev.returnValue = ""; }
  });
})();

// "?" tooltips: a single bubble, kept on screen. Hover, focus or tap; Esc closes.
(function () {
  "use strict";
  var balao = document.createElement("div");
  balao.className = "balao";
  balao.hidden = true;
  balao.setAttribute("role", "tooltip");
  document.body.appendChild(balao);
  var atual = null;

  function mostrar(icone) {
    atual = icone;
    balao.textContent = icone.dataset.dica;
    balao.hidden = false;
    var r = icone.getBoundingClientRect();
    var b = balao.getBoundingClientRect();
    var x = Math.min(Math.max(8, r.left + r.width / 2 - b.width / 2), window.innerWidth - b.width - 8);
    var y = r.bottom + 8;
    if (y + b.height > window.innerHeight - 8) y = r.top - b.height - 8;
    balao.style.left = x + "px";
    balao.style.top = y + "px";
  }
  function esconder() { atual = null; balao.hidden = true; }

  document.addEventListener("mouseover", function (ev) {
    var icone = ev.target.closest && ev.target.closest(".dica");
    if (icone) mostrar(icone); else if (atual && !atual.matches(":focus")) esconder();
  });
  document.addEventListener("focusin", function (ev) {
    if (ev.target.classList && ev.target.classList.contains("dica")) mostrar(ev.target);
  });
  document.addEventListener("focusout", function (ev) {
    if (ev.target === atual) esconder();
  });
  document.addEventListener("click", function (ev) {
    var icone = ev.target.closest && ev.target.closest(".dica");
    if (icone) {
      // Inside a <label>, clicking "?" must not toggle the checkbox.
      ev.preventDefault();
      if (atual === icone && !balao.hidden) esconder(); else mostrar(icone);
    }
  });
  window.addEventListener("scroll", esconder, { passive: true });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && atual) esconder();
  });
})();

// Searches page: inline editor with autosave (JSON fetch), instant filter
// and suggestions for a new search.
(function () {
  "use strict";
  var lista = document.getElementById("lista-buscas");
  if (!lista) return;

  function linhas() { return Array.prototype.slice.call(lista.querySelectorAll("li.b")); }
  function criaDica(texto) {
    var s = document.createElement("span");
    s.className = "dica";
    s.tabIndex = 0;
    s.setAttribute("role", "note");
    s.setAttribute("aria-label", texto);
    s.setAttribute("data-dica", texto);
    return s;
  }

  // Open / close a row.
  function alterna(li, abrir) {
    var det = li.querySelector(".b-detalhe"), nomeBtn = li.querySelector(".b-nome");
    det.hidden = !abrir;
    li.classList.toggle("aberta", abrir);
    nomeBtn.setAttribute("aria-expanded", String(abrir));
  }
  lista.addEventListener("click", function (ev) {
    var li = ev.target.closest("li.b");
    if (!li || !ev.target.closest(".b-nome")) return;
    alterna(li, li.querySelector(".b-detalhe").hidden);
  });

  // Update the row from the server response.
  function aplicar(li, b) {
    if (!b) return;
    li.dataset.nome = b.nome.toLowerCase();
    if (b.estado) li.dataset.estado = b.estado;
    li.querySelector(".b-nome-txt").textContent = b.nome;
    li.querySelector(".ponto").className = "ponto " + b.ponto + " vis-oculto";
    li.querySelector(".b-sr").textContent = b.sr;
    var est = li.querySelector(".b-estado");
    est.className = "b-estado" + (b.cls ? " " + b.cls : "");
    est.textContent = b.texto;
    if (b.texto && b.dica) {
      est.appendChild(document.createTextNode(" "));
      est.appendChild(criaDica(b.dica));
    }
    li.querySelector(".b-resumo").textContent = b.resumo;
    var al = li.querySelector(".b-alertas");
    al.textContent = b.alertas_texto;
    al.classList.toggle("zero", b.alertas === 0);
    var quando = li.querySelector(".b-quando");
    quando.textContent = b.quando;
    quando.title = b.quando_titulo;
    li.querySelector(".b-anuncios").setAttribute("aria-label", t("anúncios de %(nome)s", { nome: b.nome }));
    var pausar = li.querySelector(".b-pausar");
    var txtPausar = pausar.querySelector(".b-pausar-txt");
    if (txtPausar) txtPausar.textContent = b.pausada ? t("Retomar") : t("Pausar");
    else pausar.textContent = b.pausada ? t("Retomar") : t("Pausar");
    pausar.setAttribute("aria-checked", String(!b.pausada));
    pausar.setAttribute("aria-label",
      b.pausada ? t("Retomar %(nome)s", { nome: b.nome }) : t("Pausar %(nome)s", { nome: b.nome }));
    // The server may have cleared or created the topic.
    var top = li.querySelector('input[name="telegram_topic_id"]');
    if (top && top !== document.activeElement) top.value = b.topico;
    var opcoes = li.querySelector(".opcoes-topico");
    if (opcoes) opcoes.hidden = !b.fecha_topico;
  }

  var timers = new WeakMap();
  function status(li, texto, tipo, some) {
    var el = li.querySelector(".b-status");
    clearTimeout(timers.get(li));
    el.textContent = texto;
    el.className = "b-status" + (tipo ? " " + tipo : "");
    if (some) {
      timers.set(li, setTimeout(function () {
        el.textContent = "";
        el.className = "b-status";
      }, some));
    }
  }

  function enviar(form, corpo) {
    var opcoes = {
      method: "POST", credentials: "same-origin",
      headers: { "Accept": "application/json", "X-CSRF-Token": TOKEN }
    };
    if (corpo) {
      opcoes.headers["Content-Type"] = "application/x-www-form-urlencoded;charset=UTF-8";
      opcoes.body = corpo;
    }
    return fetch(form.getAttribute("action"), opcoes).then(function (r) {
      return r.json().then(function (j) { return { http: r.status, json: j }; },
                           function () { return { http: r.status, json: null }; });
    });
  }
  function motivo(res) {
    if (res.json && res.json.msg) return res.json.msg;
    if (res.http === 422) return t("algum valor está inválido");
    return t("o servidor respondeu %(status)s", { status: res.http });
  }

  // Autosave.
  function validar(form) {
    function v(nome) { var c = form.elements[nome]; return c ? c.value.trim() : null; }
    var teto = v("teto_eur"), nota = v("min_score"), margem = v("margem_pct"),
        inter = v("interval_minutes"), queda = v("price_drop_pct"), nome = v("name");
    if (nome !== null && nome === "") return t("o nome não pode ficar vazio");
    if (teto && Number(teto) < 0) return t("o teto não pode ser negativo");
    if (nota !== null && (nota === "" || Number(nota) < 0 || Number(nota) > 100)) return t("a nota vai de 0 a 100");
    if (margem !== null && (margem === "" || Number(margem) < 0 || Number(margem) > 100)) return t("a margem vai de 0 a 100");
    if (inter !== null && (inter === "" || Number(inter) < 1)) return t("o intervalo mínimo é 1 minuto");
    if (queda !== null && (queda === "" || Number(queda) < 1)) return t("a queda mínima é 1%");
    return "";
  }

  var filas = new WeakMap();
  function salvar(form) {
    var li = form.closest("li.b");
    var fila = filas.get(form) || { enviando: false, pendente: false };
    filas.set(form, fila);
    if (fila.enviando) { fila.pendente = true; return; }   // send the latest value afterwards
    var erro = validar(form);
    if (erro) { status(li, t("não salvou: %(motivo)s", { motivo: erro }), "erro"); return; }   // keep the typed value
    fila.enviando = true;
    status(li, t("salvando…"), "");
    enviar(form, new URLSearchParams(new FormData(form)).toString()).then(function (res) {
      if (res.json && res.json.ok) {
        aplicar(li, res.json.busca);
        status(li, t("salvo"), "ok", 3000);
      } else {
        status(li, t("não salvou: %(motivo)s", { motivo: motivo(res) }), "erro");
      }
    }, function () {
      status(li, t("não salvou: sem conexão com o servidor"), "erro");
    }).then(function () {
      fila.enviando = false;
      if (fila.pendente) { fila.pendente = false; salvar(form); }
    });
  }
  lista.addEventListener("change", function (ev) {
    if (ev.target.classList && ev.target.classList.contains("filtro-texto-ia")) return;
    var form = ev.target.closest("form.editar");
    if (form) salvar(form);
  });

  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    if (!lista.contains(form)) return;
    if (form.classList.contains("editar")) {
      // Buttons with formaction submit normally; Enter only saves.
      if (ev.submitter && ev.submitter.hasAttribute("formaction")) return;
      ev.preventDefault();
      salvar(form);
    } else if (form.classList.contains("b-pausar-form")) {
      ev.preventDefault();
      var li = form.closest("li.b"), botao = form.querySelector("button");
      status(li, t("salvando…"), "");
      enviar(form, null).then(function (res) {
        if (res.json && res.json.ok) {
          aplicar(li, res.json.busca);
          status(li, res.json.msg.replace(/\.$/, "").toLowerCase(), "ok", 3000);
        } else {
          status(li, t("não salvou: %(motivo)s", { motivo: motivo(res) }), "erro");
        }
        botao.focus();
      }, function () {
        status(li, t("não salvou: sem conexão com o servidor"), "erro");
        botao.focus();
      });
    }
  });

  // Filter.
  var filtro = document.getElementById("filtro");
  var sem = document.getElementById("sem-resultado");
  var total = document.getElementById("total");
  function filtrar() {
    var q = filtro.value.trim().toLowerCase(), vis = 0, todas = linhas();
    todas.forEach(function (li) {
      var ok = li.dataset.nome.indexOf(q) !== -1;
      li.hidden = !ok;
      if (ok) vis++;
    });
    sem.hidden = vis > 0 || todas.length === 0;
    var valores = { vistas: vis, num: todas.length };
    total.textContent = q ? t("%(vistas)s de %(num)s buscas", valores)
      : t(todas.length === 1 ? "%(num)s busca" : "%(num)s buscas", valores);
  }
  filtro.addEventListener("input", filtrar);
  filtrar();   // the browser may restore the field on back navigation

  // New search.
  var painel = document.getElementById("nova"), btnNova = document.getElementById("btn-nova");
  function abreNova(abrir) {
    painel.hidden = !abrir;
    btnNova.setAttribute("aria-expanded", String(abrir));
    btnNova.textContent = abrir ? t("× Fechar") : t("+ Nova busca");
    if (abrir) document.getElementById("nb-url").focus();
  }
  btnNova.addEventListener("click", function () { abreNova(painel.hidden); });
  painel.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") { abreNova(false); btnNova.focus(); }
  });

  // Start closed unless the URL has ?nova=1; an empty list points to the wizard.
  painel.hidden = true;
  Array.prototype.forEach.call(lista.querySelectorAll(".b-detalhe"), function (d) { d.hidden = true; });
  if (/[?&]nova=1/.test(window.location.search)) {
    painel.hidden = false;
    btnNova.setAttribute("aria-expanded", "true");
    btnNova.textContent = t("× Fechar");
  }

  var formNova = painel.querySelector("form"), sujo = document.getElementById("nb-sujo");
  formNova.addEventListener("input", function () { sujo.textContent = t("● alterações não salvas"); });
  formNova.addEventListener("submit", function () { sujo.textContent = ""; });

  // Per-search filter visibility by product profile and AI translation helper.
  var padroesFiltros = JSON.parse((document.getElementById("filtros-padrao") || {}).textContent || "{}");
  function atualizarFiltrosDoForm(form, aplicarPadrao) {
    var sel = form.querySelector('select[name="profile_key"]');
    var pk = sel ? sel.value : "";
    var def = padroesFiltros[pk] || padroesFiltros.generico || {};
    Array.prototype.forEach.call(form.querySelectorAll(".filtro-item"), function (item) {
      var perfis = item.dataset.perfis ? item.dataset.perfis.split(",") : [];
      var vis = !perfis.length || !pk || perfis.indexOf(pk) !== -1;
      item.hidden = !vis;
      if (aplicarPadrao && vis) {
        var inp = item.querySelector("input");
        if (!inp || !inp.name || inp.name.indexOf("filtro_") !== 0) return;
        var chave = inp.name.slice(7);
        if (!(chave in def)) return;
        if (inp.type === "checkbox") inp.checked = Boolean(def[chave]);
        else inp.value = def[chave] == null ? "" : String(def[chave]);
      }
    });
  }
  atualizarFiltrosDoForm(formNova, false);
  Array.prototype.forEach.call(lista.querySelectorAll("form.editar"), function (f) {
    var sel = f.querySelector('select[name="profile_key"]');
    if (sel) sel.addEventListener("change", function () { atualizarFiltrosDoForm(f, false); });
    atualizarFiltrosDoForm(f, false);
  });

  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest && ev.target.closest(".btn-traduzir-filtros");
    if (!btn) return;
    var form = btn.closest("form");
    if (!form) return;
    var caixa = form.querySelector(".filtro-texto-ia");
    var saida = form.querySelector(".filtro-ia-status");
    var salvarBtn = form.querySelector(".btn-salvar-filtros");
    var sel = form.querySelector('select[name="profile_key"]');
    var texto = caixa ? caixa.value.trim() : "";
    if (!texto) {
      if (saida) saida.textContent = t("Escreva o que deseja filtrar antes de traduzir.");
      return;
    }
    btn.disabled = true;
    if (saida) saida.textContent = t("Traduzindo…");
    var corpo = new URLSearchParams({
      profile_key: (sel && sel.value) || "generico",
      texto: texto
    }).toString();
    fetch("/searches/traduzir-filtros", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        "X-CSRF-Token": TOKEN
      },
      body: corpo
    }).then(function (r) {
      return r.json().then(function (j) { return { http: r.status, json: j }; },
                           function () { return { http: r.status, json: null }; });
    }).then(function (res) {
      if (res.json && res.json.ok && res.json.filtros) {
        Object.keys(res.json.filtros).forEach(function (chave) {
          var inp = form.querySelector('[name="filtro_' + chave + '"]');
          if (!inp) return;
          var val = res.json.filtros[chave];
          if (inp.type === "checkbox") inp.checked = Boolean(val);
          else inp.value = val == null ? "" : String(val);
        });
        if (salvarBtn) salvarBtn.hidden = false;
        if (saida) saida.textContent = res.json.msg || t("Filtros preenchidos. Confira os campos e salve.");
      } else {
        if (saida) saida.textContent = motivo(res);
      }
    }, function () {
      if (saida) saida.textContent = t("não salvou: sem conexão com o servidor");
    }).then(function () {
      btn.disabled = false;
    });
  });

  // Friendly model selector chips synced with `variantes_permitidas`.
  var catalogoEl = document.getElementById("modelos-catalogo");
  var CATALOGO_MODELOS = catalogoEl ? JSON.parse(catalogoEl.textContent || "{}") : {};

  function partesDeVariantes(valor) {
    return (valor || "").split(/[\n,]+/).map(function (s) { return s.trim(); }).filter(Boolean);
  }

  function sincronizarChips(form) {
    var box = form.querySelector(".seletor-modelos");
    var inp = form.querySelector('input[name="variantes_permitidas"]');
    if (!box || !inp) return;
    var ativos = partesDeVariantes(inp.value).map(function (s) { return s.toLowerCase(); });
    box.querySelectorAll(".chip-modelo").forEach(function (btn) {
      var pad = (btn.dataset.padrao || "").toLowerCase();
      var base = pad.replace(/\[0-9\]\*$/, "*");
      var marcado = ativos.indexOf(pad) !== -1 || (base !== pad && ativos.indexOf(base) !== -1);
      btn.setAttribute("aria-pressed", String(marcado));
    });
  }

  function desenharModelos(form, perfil) {
    var box = form.querySelector(".seletor-modelos");
    if (!box) return;
    var lista = CATALOGO_MODELOS[perfil] || [];
    var cont = box.querySelector(".modelos-chips");
    if (!cont) return;
    box.hidden = lista.length === 0;
    cont.replaceChildren.apply(cont, lista.map(function (par) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "chip-modelo";
      b.dataset.padrao = par[0];
      b.setAttribute("aria-pressed", "false");
      b.textContent = par[1];
      return b;
    }));
    sincronizarChips(form);
  }

  document.querySelectorAll("form").forEach(function (form) {
    if (form.querySelector(".seletor-modelos")) sincronizarChips(form);
  });

  document.addEventListener("change", function (ev) {
    if (ev.target.name === "profile_key") {
      var form = ev.target.closest("form");
      if (form) desenharModelos(form, ev.target.value);
    } else if (ev.target.name === "variantes_permitidas") {
      var form2 = ev.target.closest("form");
      if (form2) sincronizarChips(form2);
    }
  });

  document.addEventListener("input", function (ev) {
    if (ev.target.name === "variantes_permitidas") {
      var form = ev.target.closest("form");
      if (form) sincronizarChips(form);
    }
  });

  document.addEventListener("click", function (ev) {
    var chip = ev.target.closest && ev.target.closest(".chip-modelo");
    if (!chip) return;
    var form = chip.closest("form");
    var inp = form && form.querySelector('input[name="variantes_permitidas"]');
    if (!inp) return;
    var pad = chip.dataset.padrao || "";
    var padLow = pad.toLowerCase();
    var baseLow = padLow.replace(/\[0-9\]\*$/, "*");
    var atuais = partesDeVariantes(inp.value);
    var jaTem = atuais.some(function (p) {
      var low = p.toLowerCase();
      return low === padLow || (baseLow !== padLow && low === baseLow);
    });
    if (jaTem) {
      atuais = atuais.filter(function (p) {
        var low = p.toLowerCase();
        return low !== padLow && (baseLow === padLow || low !== baseLow);
      });
    } else {
      atuais.push(pad);
    }
    inp.value = atuais.join(", ");
    sincronizarChips(form);
    inp.dispatchEvent(new Event("change", { bubbles: true }));
    if (form.closest("#nova")) { tocados.modelos = true; avisarModelos(); }
  });

  // Click on "limpar" drops the stored patterns that no model button writes.
  document.addEventListener("click", function (ev) {
    var botao = ev.target.closest && ev.target.closest(".btn-limpar-variantes");
    if (!botao) return;
    var bloco = botao.closest(".variantes-extras");
    var form = botao.closest("form");
    var inp = form && form.querySelector('input[name="variantes_permitidas"]');
    if (!inp || !bloco) return;
    var extras = JSON.parse(bloco.dataset.extras || "[]").map(function (e) { return e.toLowerCase(); });
    inp.value = partesDeVariantes(inp.value).filter(function (p) {
      return extras.indexOf(p.toLowerCase()) === -1;
    }).join(", ");
    bloco.remove();
    sincronizarChips(form);
    inp.dispatchEvent(new Event("change", { bubbles: true }));
  });

  // New search: one field; the server reads it and fills in the rest.
  var url = document.getElementById("nb-url"), nome = document.getElementById("nb-nome"),
      perfil = document.getElementById("nb-perfil"), sug = document.getElementById("nb-sugestao"),
      teto = document.getElementById("nb-teto"), avPreco = document.getElementById("nb-aviso-preco"),
      avModelos = document.getElementById("nb-aviso-modelos"), local = document.getElementById("nb-local"),
      raio = document.getElementById("nb-raio"),
      variantes = formNova.querySelector('input[name="variantes_permitidas"]');
  var tocados = { nome: false, perfil: false, teto: false, modelos: false };
  var trazidos = [], ultimoPerfil = "", pedido = 0, espera = 0;

  nome.addEventListener("input", function () { tocados.nome = nome.value !== ""; });
  teto.addEventListener("input", function () { tocados.teto = teto.value !== ""; });
  perfil.addEventListener("change", function () {
    tocados.perfil = perfil.value !== "";
    tocados.modelos = false;
    variantes.value = "";
    pedir(false);
  });

  function marcados() {
    return Array.prototype.filter.call(formNova.querySelectorAll(".chip-modelo"), function (b) {
      return b.getAttribute("aria-pressed") === "true";
    }).map(function (b) { return b.dataset.padrao; });
  }
  // A text search also brings models the user did not pick: say they will not alert.
  function avisarModelos() {
    var escolhidos = marcados();
    var faltam = escolhidos.length ? trazidos.filter(function (p) { return escolhidos.indexOf(p) === -1; }) : [];
    var rotulos = (CATALOGO_MODELOS[perfil.value] || []).filter(function (par) {
      return faltam.indexOf(par[0]) !== -1;
    }).map(function (par) { return par[1]; });
    avModelos.hidden = rotulos.length === 0;
    avModelos.textContent = rotulos.length
      ? t("Também aparecem nesta busca, mas não vão avisar: %(modelos)s.", { modelos: rotulos.join(", ") }) : "";
  }

  function mostrarSugestao(texto, classe, busca) {
    sug.textContent = texto;
    sug.className = "ajuda" + (classe ? " " + classe : "");
    if (busca) {
      var a = document.createElement("a");
      a.href = "#b-" + busca.id;
      a.className = "ver-busca";
      a.dataset.abre = busca.id;
      a.textContent = t("Ver a busca que já existe");
      sug.appendChild(document.createTextNode(" "));
      sug.appendChild(a);
    }
    sug.hidden = !texto;
  }

  function aplicarLeitura(j, mostrarErro) {
    if (!j.ok) { mostrarSugestao(mostrarErro ? j.msg : "", "erro"); return; }
    mostrarSugestao(j.duplicada ? t("Você já tem esta busca: %(nome)s.", { nome: j.duplicada.nome }) : "",
                    "", j.duplicada);
    // What the user typed is never overwritten.
    if (!tocados.nome) nome.value = j.nome;
    if (!tocados.perfil) perfil.value = j.perfil;
    if (!tocados.teto) teto.value = j.teto == null ? "" : String(j.teto);
    avPreco.textContent = j.aviso_preco;
    avPreco.hidden = !j.aviso_preco;
    var mudou = perfil.value !== ultimoPerfil;
    if (mudou) { ultimoPerfil = perfil.value; desenharModelos(formNova, perfil.value); }
    trazidos = j.trazidos;
    if (mudou || !tocados.modelos) {
      variantes.value = j.marcar.join(", ");
      tocados.modelos = false;
      sincronizarChips(formNova);
    }
    avisarModelos();
  }

  function pedir(mostrarErro) {
    var texto = url.value.trim();
    var n = ++pedido;
    if (!texto) { mostrarSugestao("", ""); avPreco.hidden = true; avModelos.hidden = true; return; }
    var q = "texto=" + encodeURIComponent(texto) +
      (tocados.perfil && perfil.value ? "&perfil=" + encodeURIComponent(perfil.value) : "");
    fetch("/searches/interpretar?" + q, { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (j) { if (n === pedido) aplicarLeitura(j, mostrarErro); }, function () {});
  }
  url.addEventListener("input", function () {
    clearTimeout(espera);
    espera = setTimeout(function () { pedir(false); }, 350);
  });
  url.addEventListener("change", function () { clearTimeout(espera); pedir(true); });

  function mostraRaio() { raio.disabled = !local.checked; }
  local.addEventListener("change", mostraRaio);

  // The browser may restore the fields on back navigation.
  ultimoPerfil = perfil.value;
  mostraRaio();
  if (url.value.trim()) pedir(false);

  // Links to an existing search open its row.
  function abrirBusca(id) {
    var li = document.getElementById("b-" + id);
    if (!li) return;
    alterna(li, true);
    li.scrollIntoView({ block: "center" });
  }
  document.addEventListener("click", function (ev) {
    var link = ev.target.closest && ev.target.closest(".ver-busca");
    if (!link) return;
    ev.preventDefault();
    abrirBusca(link.dataset.abre);
  });
  var daHash = /^#b-(\d+)$/.exec(window.location.hash);
  if (daHash) abrirBusca(daHash[1]);
})();

// Listings: select filters submit on change; text fields still use the button.
(function () {
  "use strict";
  var form = document.getElementById("a-filtros");
  if (!form) return;
  form.addEventListener("change", function (ev) {
    var c = ev.target;
    if (c.name === "search_id" || c.name === "dias" || c.name === "status" || c.name === "ordem") form.submit();
  });
})();

// Review pages: comment shortcuts, save via JSON fetch, auto-submitting filters.
(function () {
  "use strict";
  var lista = document.querySelector(".r-lista");
  var filtros = document.getElementById("r-filtros");
  if (filtros) {
    filtros.addEventListener("change", function (ev) {
      if (ev.target.tagName === "SELECT") filtros.submit();
    });
  }
  if (!lista) return;

  Array.prototype.forEach.call(lista.querySelectorAll(".r-atalhos"), function (a) { a.hidden = false; });

  function status(form, texto, tipo) {
    var el = form.querySelector(".r-status");
    el.textContent = texto;
    el.className = "r-status" + (tipo ? " " + tipo : "");
  }

  function atualizaMenu(n) {
    var link = document.querySelector('.tabs a[href="/enviados"]');
    if (!link || typeof n !== "number") return;
    var conta = link.querySelector(".conta");
    if (n <= 0) {
      if (conta) conta.remove();
      link.removeAttribute("aria-label");
      return;
    }
    if (!conta) {
      conta = document.createElement("span");
      conta.className = "conta";
      link.appendChild(document.createTextNode(" "));
      link.appendChild(conta);
    }
    conta.textContent = String(n);
    link.setAttribute("aria-label", t(n === 1 ? "Revisar, %(num)s alerta sem comentário"
      : "Revisar, %(num)s alertas sem comentário", { num: n }));
  }

  var enviando = new WeakSet();
  function salvar(form) {
    if (enviando.has(form)) return;
    enviando.add(form);
    var item = form.closest(".r-item");
    status(form, t("salvando…"), "");
    fetch(form.getAttribute("action"), {
      method: "POST", credentials: "same-origin",
      headers: { "Accept": "application/json", "X-CSRF-Token": TOKEN,
                 "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8" },
      body: new URLSearchParams(new FormData(form)).toString()
    }).then(function (r) {
      return r.json().then(function (j) { return { http: r.status, json: j }; },
                           function () { return { http: r.status, json: null }; });
    }).then(function (res) {
      var j = res.json;
      if (j && j.ok) {
        item.classList.toggle("revisado", !!j.revisado);
        status(form, j.revisado ? t("salvo") : t("comentário removido"), "ok");
        atualizaMenu(j.sem_revisao);
      } else {
        var porque = (j && j.msg) || t("o servidor respondeu %(status)s", { status: res.http });
        status(form, t("não salvou: %(motivo)s", { motivo: porque }), "erro");
      }
    }, function () {
      status(form, t("não salvou: sem conexão com o servidor"), "erro");
    }).then(function () { enviando.delete(form); });
  }

  lista.addEventListener("click", function (ev) {
    var botao = ev.target.closest("button[data-atalho]");
    if (!botao) return;
    var form = botao.closest("form"), caixa = form.elements.comentario;
    var texto = botao.dataset.atalho, atual = caixa.value.trim();
    if (atual.split("; ").indexOf(texto) === -1) {
      caixa.value = atual ? atual + "; " + texto : texto;
    }
    var devia = form.elements.devia_avisar;
    if (devia && botao.dataset.devia) devia.checked = botao.dataset.devia === "1";
    salvar(form);
  });

  lista.addEventListener("submit", function (ev) {
    ev.preventDefault();
    salvar(ev.target);
  });

  lista.addEventListener("change", function (ev) {
    if (ev.target.name === "devia_avisar") salvar(ev.target.form);
  });

  lista.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey) && ev.target.tagName === "TEXTAREA") {
      ev.preventDefault();
      salvar(ev.target.form);
    }
  });
})();

// System page: a hash link opens its <details> section, and heavy sections
// (data-fragmento) fetch their body the first time they open.
(function () {
  "use strict";
  var raiz = document.querySelector(".sistema");
  if (!raiz) return;

  function abrirDoHash() {
    var id = decodeURIComponent(window.location.hash.slice(1));
    var alvo = id && document.getElementById(id);
    if (alvo && alvo.tagName === "DETAILS") alvo.open = true;
  }
  abrirDoHash();
  window.addEventListener("hashchange", abrirDoHash);
  raiz.addEventListener("click", function (ev) {
    var link = ev.target.closest && ev.target.closest('a[href^="#"]');
    if (!link) return;
    var alvo = document.getElementById(link.getAttribute("href").slice(1));
    if (alvo && alvo.tagName === "DETAILS") alvo.open = true;
  });

  raiz.querySelectorAll("details[data-fragmento]").forEach(function (secao) {
    var corpo = secao.querySelector(".corpo");
    var carregando = false, carregada = false;
    function carregar() {
      if (!secao.open || carregando || carregada) return;
      carregando = true;
      var aviso = corpo.querySelector("[data-carregando]");
      if (aviso && aviso.firstChild) aviso.firstChild.textContent = t("Carregando…") + " ";
      corpo.setAttribute("aria-busy", "true");
      fetch(secao.dataset.fragmento, { credentials: "same-origin" })
        .then(function (r) {
          if (!r.ok) throw new Error(r.status);
          return r.text();
        })
        .then(function (html) {
          corpo.innerHTML = html;
          carregada = true;
        })
        .catch(function () {
          if (aviso && aviso.firstChild) {
            aviso.firstChild.textContent = t("Não carregou. Feche e abra de novo, ou use o link:") + " ";
          }
        })
        .then(function () {
          carregando = false;
          corpo.removeAttribute("aria-busy");
        });
    }
    secao.addEventListener("toggle", carregar);
    carregar();
  });
})();

// City fields: fill the shared <datalist> as the user types.
(function () {
  var opcoes = document.getElementById("municipios");
  if (!opcoes) return;
  var ultimo = "";
  document.addEventListener("input", function (ev) {
    if (ev.target.getAttribute("list") !== "municipios") return;
    var q = ev.target.value.trim();
    if (q.length < 2 || q === ultimo) return;
    ultimo = q;
    fetch("/municipios?q=" + encodeURIComponent(q))
      .then(function (r) { return r.json(); })
      .then(function (rotulos) {
        if (q !== ultimo) return;   // a newer request is on its way
        opcoes.replaceChildren.apply(opcoes, rotulos.map(function (rotulo) {
          var o = document.createElement("option");
          o.value = rotulo;
          return o;
        }));
      });
  });
})();

// Theme toggle (light/dark), persisted in localStorage.
(function () {
  "use strict";
  var btn = document.getElementById("btn-tema");
  if (!btn) return;
  var raiz = document.documentElement;
  var mediaClaro = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)");

  function temaAtual() {
    if (raiz.dataset.tema === "light" || raiz.dataset.tema === "dark") return raiz.dataset.tema;
    return mediaClaro && mediaClaro.matches ? "light" : "dark";
  }

  function atualizarBotao() {
    var claro = temaAtual() === "light";
    var rotulo = claro ? t("Mudar para tema escuro") : t("Mudar para tema claro");
    btn.setAttribute("aria-label", rotulo);
    btn.setAttribute("title", rotulo);
  }

  btn.addEventListener("click", function () {
    var proximo = temaAtual() === "light" ? "dark" : "light";
    raiz.dataset.tema = proximo;
    try { localStorage.setItem("tema", proximo); } catch (_) { /* ignore */ }
    atualizarBotao();
  });
  atualizarBotao();
})();

// Listings view toggle (Grid default <-> List), persisted in localStorage.
(function () {
  "use strict";
  var grupo = document.getElementById("a-visao");
  var lista = document.querySelector(".a-lista");
  if (!grupo || !lista) return;
  var botoes = Array.prototype.slice.call(grupo.querySelectorAll("button[data-visao]"));

  function aplicarVisao(modo) {
    var modoFinal = modo === "lista" ? "lista" : "grade";
    document.documentElement.dataset.visao = modoFinal;
    botoes.forEach(function (b) {
      b.setAttribute("aria-pressed", String(b.dataset.visao === modoFinal));
    });
  }

  try {
    var salvo = localStorage.getItem("visao_anuncios");
    aplicarVisao(salvo === "lista" ? "lista" : "grade");
  } catch (_) {
    aplicarVisao("grade");
  }

  grupo.addEventListener("click", function (ev) {
    var btn = ev.target.closest && ev.target.closest("button[data-visao]");
    if (!btn) return;
    var modo = btn.dataset.visao === "lista" ? "lista" : "grade";
    aplicarVisao(modo);
    try { localStorage.setItem("visao_anuncios", modo); } catch (_) { /* ignore */ }
  });
})();
