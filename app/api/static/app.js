// Comportamentos leves do painel, sem framework.
// 1. Aviso (flash) que some sozinho e tira o ?msg= da URL (F5 nao repete).
// 2. Secao com alteracao nao salva: cada <form data-secao="..."> vigia os
//    proprios campos. O botao Salvar de UMA secao nunca grava outra; se houver
//    outra secao alterada, o painel pergunta antes de enviar.
// 3. Botao "copiar" ao lado dos segredos.
// 4. Anuncios: o filtro envia sozinho ao mudar Busca, Periodo ou Situacao.
(function () {
  "use strict";

  // ---------------------------------------------------------------- flash
  var flash = document.querySelector(".flash");
  if (flash) {
    var fechar = flash.querySelector(".fechar");
    if (fechar) fechar.addEventListener("click", function () { flash.remove(); });
    if (window.history && window.location.search.indexOf("msg=") !== -1) {
      var url = new URL(window.location.href);
      url.searchParams.delete("msg");
      window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    }
  }

  // --------------------------------------------- secoes com Salvar proprio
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
          "Este botão salva SÓ a seção \"" + form.dataset.secao + "\".\n\n" +
          "Estas outras seções têm alterações que NÃO serão salvas:\n" +
          outras.join("\n") + "\n\nContinuar mesmo assim?");
        if (!ok) { ev.preventDefault(); return; }
      }
      form.dataset.enviando = "1";
    });
  });

  window.addEventListener("beforeunload", function (ev) {
    var pendente = secoes.some(function (f) { return f.dataset.sujo && !f.dataset.enviando; });
    if (pendente) { ev.preventDefault(); ev.returnValue = ""; }
  });

  // ------------------------------------------------------------- copiar
  document.querySelectorAll("[data-copiar]").forEach(function (botao) {
    botao.addEventListener("click", function () {
      var alvo = document.getElementById(botao.dataset.copiar);
      if (!alvo) return;
      var texto = alvo.value || alvo.textContent || "";
      var feito = function () {
        var antes = botao.textContent;
        botao.textContent = "copiado";
        setTimeout(function () { botao.textContent = antes; }, 1200);
      };
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(texto).then(feito);
      } else {
        alvo.select && alvo.select();
        document.execCommand("copy");
        feito();
      }
    });
  });
})();

// 4. Dica "?": um balao so, posicionado junto ao icone e preso na tela.
//    Mouse: passar por cima. Teclado: Tab ate o icone. Toque: tocar.
//    Esc fecha.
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
      // dentro de um <label>, o clique no "?" nao deve marcar o checkbox
      ev.preventDefault();
      if (atual === icone && !balao.hidden) esconder(); else mostrar(icone);
    }
  });
  window.addEventListener("scroll", esconder, { passive: true });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && atual) esconder();
  });
})();

// 5. Tela de Buscas (so roda onde existe #lista-buscas). Melhoria progressiva:
//    sem JS tudo e POST + redirect; com JS a linha abre sem recarregar, o editor
//    salva sozinho (fetch com Accept: application/json), Pausar/Retomar nao
//    recarrega, o filtro e instantaneo e a Nova busca ganha sugestoes.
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

  // ---------------------------------------------------------- abrir / fechar
  function alterna(li, abrir) {
    var det = li.querySelector(".b-detalhe"), abrirBtn = li.querySelector(".b-abrir"),
        nomeBtn = li.querySelector(".b-nome");
    det.hidden = !abrir;
    li.classList.toggle("aberta", abrir);
    nomeBtn.setAttribute("aria-expanded", String(abrir));
    abrirBtn.setAttribute("aria-expanded", String(abrir));
    abrirBtn.setAttribute("aria-label", (abrir ? "fechar " : "abrir ") + nomeBtn.textContent);
    abrirBtn.firstChild.nodeValue = (abrir ? "fechar" : "abrir") + " ";
  }
  lista.addEventListener("click", function (ev) {
    var li = ev.target.closest("li.b");
    if (!li || !ev.target.closest(".b-nome, .b-abrir")) return;
    alterna(li, li.querySelector(".b-detalhe").hidden);
  });

  // -------------------------------------------- atualizar a linha com a resposta
  function aplicar(li, b) {
    if (!b) return;
    li.dataset.nome = b.nome.toLowerCase();
    li.querySelector(".b-nome").textContent = b.nome;
    li.querySelector(".ponto").className = "ponto " + b.ponto;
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
    li.querySelector(".b-anuncios").setAttribute("aria-label", "anúncios de " + b.nome);
    var pausar = li.querySelector(".b-pausar");
    pausar.textContent = b.pausada ? "Retomar" : "Pausar";
    pausar.setAttribute("aria-label", (b.pausada ? "Retomar " : "Pausar ") + b.nome);
    var abrirBtn = li.querySelector(".b-abrir");
    abrirBtn.setAttribute("aria-label",
      (abrirBtn.getAttribute("aria-expanded") === "true" ? "fechar " : "abrir ") + b.nome);
    // o servidor pode ter limpado ou criado o topico (troca de chat, sensor virando alerta)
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
      headers: { "Accept": "application/json" }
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
    if (res.http === 422) return "algum valor está inválido";
    return "o servidor respondeu " + res.http;
  }

  // ------------------------------------------------ salvamento automatico
  function validar(form) {
    function v(nome) { var c = form.elements[nome]; return c ? c.value.trim() : null; }
    var teto = v("teto_eur"), nota = v("min_score"), margem = v("margem_pct"),
        inter = v("interval_minutes"), queda = v("price_drop_pct"), nome = v("name");
    if (nome !== null && nome === "") return "o nome não pode ficar vazio";
    if (teto && Number(teto) < 0) return "o teto não pode ser negativo";
    if (nota !== null && (nota === "" || Number(nota) < 0 || Number(nota) > 100)) return "a nota vai de 0 a 100";
    if (margem !== null && (margem === "" || Number(margem) < 0 || Number(margem) > 100)) return "a margem vai de 0 a 100";
    if (inter !== null && (inter === "" || Number(inter) < 1)) return "o intervalo mínimo é 1 minuto";
    if (queda !== null && (queda === "" || Number(queda) < 1)) return "a queda mínima é 1%";
    return "";
  }

  var filas = new WeakMap();   // form -> { enviando, pendente }
  function salvar(form) {
    var li = form.closest("li.b");
    var fila = filas.get(form) || { enviando: false, pendente: false };
    filas.set(form, fila);
    if (fila.enviando) { fila.pendente = true; return; }   // manda a ultima depois
    var erro = validar(form);
    if (erro) { status(li, "não salvou: " + erro, "erro"); return; }   // o campo mantem o valor
    fila.enviando = true;
    status(li, "salvando…", "");
    enviar(form, new URLSearchParams(new FormData(form)).toString()).then(function (res) {
      if (res.json && res.json.ok) {
        aplicar(li, res.json.busca);
        status(li, "salvo", "ok", 3000);
      } else {
        status(li, "não salvou: " + motivo(res), "erro");
      }
    }, function () {
      status(li, "não salvou: sem conexão com o servidor", "erro");
    }).then(function () {
      fila.enviando = false;
      if (fila.pendente) { fila.pendente = false; salvar(form); }
    });
  }
  lista.addEventListener("change", function (ev) {
    var form = ev.target.closest("form.editar");
    if (form) salvar(form);
  });

  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    if (!lista.contains(form)) return;
    if (form.classList.contains("editar")) {
      // Refazer baseline / Criar topico (formaction) seguem como POST normal;
      // Enter num campo so salva.
      if (ev.submitter && ev.submitter.hasAttribute("formaction")) return;
      ev.preventDefault();
      salvar(form);
    } else if (form.classList.contains("b-pausar-form")) {
      ev.preventDefault();
      var li = form.closest("li.b"), botao = form.querySelector("button");
      status(li, "salvando…", "");
      enviar(form, null).then(function (res) {
        if (res.json && res.json.ok) {
          aplicar(li, res.json.busca);
          status(li, res.json.msg.replace(/\.$/, "").toLowerCase(), "ok", 3000);
        } else {
          status(li, "não salvou: " + motivo(res), "erro");
        }
        botao.focus();
      }, function () {
        status(li, "não salvou: sem conexão com o servidor", "erro");
        botao.focus();
      });
    }
  });

  // ---------------------------------------------------------------- filtro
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
    total.textContent = q ? vis + " de " + todas.length + " buscas"
      : todas.length + (todas.length === 1 ? " busca" : " buscas");
  }
  filtro.addEventListener("input", filtrar);
  filtrar();   // o navegador pode devolver o campo preenchido ao voltar na pagina

  // ----------------------------------------------------------- nova busca
  var painel = document.getElementById("nova"), btnNova = document.getElementById("btn-nova");
  function abreNova(abrir) {
    painel.hidden = !abrir;
    btnNova.setAttribute("aria-expanded", String(abrir));
    btnNova.textContent = abrir ? "× Fechar" : "+ Nova busca";
    if (abrir) document.getElementById("nb-url").focus();
  }
  btnNova.addEventListener("click", function () { abreNova(painel.hidden); });
  painel.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") { abreNova(false); btnNova.focus(); }
  });

  // Estado inicial (so com JS): painel fechado, a menos que nao haja busca
  // nenhuma ou a URL traga ?nova=1. Sem JS ele fica aberto, como o HTML manda.
  painel.hidden = true;
  Array.prototype.forEach.call(lista.querySelectorAll(".b-detalhe"), function (d) { d.hidden = true; });
  if (linhas().length === 0 || /[?&]nova=1/.test(window.location.search)) {
    painel.hidden = false;
    btnNova.setAttribute("aria-expanded", "true");
    btnNova.textContent = "× Fechar";
  }

  var url = document.getElementById("nb-url"), nome = document.getElementById("nb-nome"),
      perfil = document.getElementById("nb-perfil"), sug = document.getElementById("nb-sugestao"),
      teto = document.getElementById("nb-teto"), vari = document.getElementById("nb-var"),
      avTeto = document.getElementById("nb-aviso-teto"), local = document.getElementById("nb-local"),
      raioCampo = document.getElementById("nb-raio-campo");

  function params() {
    try { return new URL(url.value.trim()).searchParams; } catch (e) { return null; }
  }
  function textoDaUrl() {
    var q = params();
    if (!q) return "";
    var cat = q.get("category_id") || q.get("category_ids") || "";
    return ((q.get("keywords") || "") + " categoria=" + cat.split(",")[0] + ";").toLowerCase();
  }
  function sugerir() {
    var q = params(), kw = q && (q.get("keywords") || "").trim();
    // o Nome so e sugerido enquanto o dono nao digitou nele
    if (kw && nome.dataset.tocado !== "1") {
      nome.value = kw.replace(/\b\w/g, function (c) { return c.toUpperCase(); });
    }
    var texto = textoDaUrl();
    var achada = Array.prototype.find.call(perfil.options, function (o) {
      return o.dataset.sugere && o.dataset.sugere.split(",").some(function (t) {
        return texto.indexOf(t) !== -1;
      });
    });
    sug.hidden = !achada || achada.value === perfil.value;
    sug.textContent = sug.hidden ? "" :
      "Pela URL, parece ser " + achada.text + ". Confira o Nome e o Tipo de produto.";
  }
  nome.addEventListener("input", function () { nome.dataset.tocado = nome.value ? "1" : ""; });
  url.addEventListener("input", sugerir);
  perfil.addEventListener("change", sugerir);
  function avisarTeto() { avTeto.hidden = !(teto.value.trim() && !vari.value.trim()); }
  teto.addEventListener("input", avisarTeto);
  vari.addEventListener("input", avisarTeto);
  function mostraRaio() { raioCampo.hidden = !local.checked; }
  local.addEventListener("change", mostraRaio);

  var formNova = painel.querySelector("form"), sujo = document.getElementById("nb-sujo");
  formNova.addEventListener("input", function () { sujo.textContent = "● alterações não salvas"; });
  formNova.addEventListener("submit", function () { sujo.textContent = ""; });

  // o navegador pode devolver os campos preenchidos ao voltar na pagina
  sugerir();
  avisarTeto();
  mostraRaio();
})();

// ------------------------------------------------------------------ anuncios
// Lista de Anuncios: mudar Busca, Periodo ou Situacao envia o filtro sozinho.
// O texto e a nota minima continuam pelo botao Filtrar (nao enviar a cada tecla).
(function () {
  "use strict";
  var form = document.getElementById("a-filtros");
  if (!form) return;
  form.addEventListener("change", function (ev) {
    var c = ev.target;
    if (c.name === "search_id" || c.name === "dias" || c.name === "status") form.submit();
  });
})();

// ---------------------------------------------------------- onda 5: revisar
// Enviados e Calados: atalhos de comentario (aparecem so com JS), Salvar por
// fetch com Accept: application/json (o cartao ganha "revisado" sem recarregar)
// e o filtro de Busca/Revisao que envia sozinho. Sem JS e POST + redirect.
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
    link.setAttribute("aria-label", "Revisar, " + n + (n === 1 ? " alerta sem comentário" : " alertas sem comentário"));
  }

  var enviando = new WeakSet();
  function salvar(form) {
    if (enviando.has(form)) return;
    enviando.add(form);
    var item = form.closest(".r-item");
    status(form, "salvando…", "");
    fetch(form.getAttribute("action"), {
      method: "POST", credentials: "same-origin",
      headers: { "Accept": "application/json",
                 "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8" },
      body: new URLSearchParams(new FormData(form)).toString()
    }).then(function (r) {
      return r.json().then(function (j) { return { http: r.status, json: j }; },
                           function () { return { http: r.status, json: null }; });
    }).then(function (res) {
      var j = res.json;
      if (j && j.ok) {
        item.classList.toggle("revisado", !!j.revisado);
        status(form, j.revisado ? "salvo" : "comentário removido", "ok");
        atualizaMenu(j.sem_revisao);
      } else {
        status(form, "não salvou: " + ((j && j.msg) || "o servidor respondeu " + res.http), "erro");
      }
    }, function () {
      status(form, "não salvou: sem conexão com o servidor", "erro");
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

// ---------- onda 4: sistema ----------
// Tela de Sistema (so roda onde existe .sistema). Melhoria progressiva:
//  - link de ancora (#filas-ia) abre a secao <details> que ele aponta;
//  - secao pesada (data-fragmento) busca o corpo so na primeira vez que abre.
//    Sem JS, o link "ver em pagina propria" da secao abre a mesma coisa.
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
      if (aviso && aviso.firstChild) aviso.firstChild.textContent = "Carregando… ";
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
            aviso.firstChild.textContent = "Não carregou. Feche e abra de novo, ou use o link: ";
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
