// Comportamentos leves do painel, sem framework.
// 1. Aviso (flash) que some sozinho e tira o ?msg= da URL (F5 nao repete).
// 2. Secao com alteracao nao salva: cada <form data-secao="..."> vigia os
//    proprios campos. O botao Salvar de UMA secao nunca grava outra; se houver
//    outra secao alterada, o painel pergunta antes de enviar.
// 3. Botao "copiar" ao lado dos segredos.
// 4. Filtro instantaneo de tabela/lista (data-filtro="#alvo").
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

  // ------------------------------------------------------ filtro rapido
  document.querySelectorAll("input[data-filtro]").forEach(function (entrada) {
    var alvo = document.querySelector(entrada.dataset.filtro);
    if (!alvo) return;
    entrada.addEventListener("input", function () {
      var termo = entrada.value.trim().toLowerCase();
      alvo.querySelectorAll("[data-busca]").forEach(function (linha) {
        var texto = linha.dataset.busca.toLowerCase();
        linha.style.display = !termo || texto.indexOf(termo) !== -1 ? "" : "none";
      });
    });
  });
})();

// 5. Dica "?": um balao so, posicionado junto ao icone e preso na tela.
//    Mouse: passar por cima. Teclado: Tab ate o icone. Toque: tocar.
// 6. [data-alterna="id"]: mostra/esconde um bloco (detalhes de uma busca).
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

  document.querySelectorAll("[data-alterna]").forEach(function (botao) {
    var alvo = document.getElementById(botao.dataset.alterna);
    if (!alvo) return;
    botao.setAttribute("aria-expanded", String(!alvo.hidden));
    botao.addEventListener("click", function () {
      alvo.hidden = !alvo.hidden;
      botao.setAttribute("aria-expanded", String(!alvo.hidden));
      var a = botao.dataset.textoAberto, f = botao.dataset.textoFechado;
      if (a && f) botao.textContent = alvo.hidden ? f : a;
    });
  });
})();

// 7. Formulario de busca nova: sugere o tipo de produto pelas palavras da URL
//    (so sugere; quem escolhe e o dono) e avisa de teto sem variantes.
(function () {
  "use strict";
  var url = document.getElementById("nb-url");
  var perfil = document.getElementById("nb-perfil");
  var sugestao = document.getElementById("nb-sugestao");
  var teto = document.getElementById("nb-teto");
  var variantes = document.getElementById("nb-var");
  var aviso = document.getElementById("nb-aviso-teto");
  if (!url || !perfil) return;

  function textoDaUrl() {
    try {
      var q = new URL(url.value.trim()).searchParams;
      var categoria = q.get("category_id") || q.get("category_ids") || "";
      return ((q.get("keywords") || "") + " categoria=" + categoria.split(",")[0] + ";")
        .toLowerCase();
    } catch (erro) {
      return "";
    }
  }

  function sugerir() {
    var texto = textoDaUrl();
    var achada = Array.prototype.find.call(perfil.options, function (opcao) {
      return opcao.dataset.sugere && opcao.dataset.sugere.split(",").some(function (termo) {
        return texto.indexOf(termo) !== -1;
      });
    });
    sugestao.hidden = !achada || achada.value === perfil.value;
    sugestao.textContent = sugestao.hidden ? "" :
      "Pela URL, parece ser " + achada.text + ". Confira e escolha em Tipo de produto.";
  }

  function avisar() {
    aviso.hidden = !(teto.value.trim() && !variantes.value.trim());
  }

  url.addEventListener("input", sugerir);
  perfil.addEventListener("change", sugerir);
  teto.addEventListener("input", avisar);
  variantes.addEventListener("input", avisar);
  // o navegador pode devolver os campos preenchidos ao voltar na pagina
  sugerir();
  avisar();
})();
