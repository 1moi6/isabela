/* =============================================================================
   Contas na página de administração: criar, listar, redefinir senha,
   ativar, desativar e remover.

   A senha temporária aparece uma única vez, numa caixa que só some quando a
   pessoa fecha — um aviso que some em seis segundos levaria a senha junto
   antes de ela ser copiada. O servidor não a guarda: perdeu, sorteia outra.
   ========================================================================== */

function mostrarSenhaEntregue(login, senha) {
  const area = document.getElementById("senha-entregue");
  area.replaceChildren();
  const caixa = el("div", "senha-entregue");
  caixa.append(el("span", null, `Senha temporária de ${login}:`));
  caixa.append(el("code", null, senha));
  const botaoCopiar = el("button", "botao", "Copiar");
  botaoCopiar.addEventListener("click", () => copiar(`${login}\n${senha}`, botaoCopiar));
  const fechar = el("button", "botao botao--discreto", "Já anotei");
  fechar.addEventListener("click", () => area.replaceChildren());
  caixa.append(botaoCopiar, fechar);
  caixa.append(el("span", "campo__ajuda",
    "Ela não será mostrada de novo. A pessoa troca no primeiro acesso."));
  area.append(caixa);
}

/** Botão que pede um segundo clique antes de agir. Sem confirm() do navegador. */
function botaoConfirmado(texto, acao) {
  const botao = el("button", "botao botao--discreto", texto);
  botao.addEventListener("click", async () => {
    if (botao.dataset.confirmando !== "sim") {
      botao.dataset.confirmando = "sim";
      botao.textContent = "confirmar?";
      setTimeout(() => {
        botao.dataset.confirmando = "";
        botao.textContent = texto;
      }, 4000);
      return;
    }
    await acao();
  });
  return botao;
}

async function ajustarConta(login, campos, sucesso) {
  try {
    await api(`/api/usuarios/${encodeURIComponent(login)}`, {
      method: "POST",
      body: JSON.stringify(campos),
    });
    avisar(sucesso, "ok");
    carregarContas();
  } catch (erro) {
    avisar(`Não foi possível: ${erro.message}`, "erro");
  }
}

function cartaoConta(conta) {
  const cartao = el("article", "questao");
  const cabeca = el("div", "questao__cabeca");
  cabeca.append(el("span", "questao__id", conta.nome));
  cabeca.append(el("span", "questao__meta", `usuário: ${conta.login} · banco: ${conta.identificador}`));
  if (conta.admin) cabeca.append(el("span", "etiqueta etiqueta--ok", "administra"));
  if (!conta.ativo) cabeca.append(el("span", "etiqueta etiqueta--erro", "desativada"));
  if (conta.trocar_senha) cabeca.append(el("span", "etiqueta", "senha temporária"));
  if (conta.usa_chave_do_servidor) {
    const usadas = conta.usos_da_chave_do_servidor || 0;
    const restantes = conta.cota ? Math.max(0, conta.cota - usadas) : null;
    cabeca.append(el(
      "span",
      `etiqueta etiqueta--${restantes === 0 ? "erro" : "ok"}`,
      restantes === null ? "servidor banca" : `servidor banca · ${restantes} de ${conta.cota} restantes`,
    ));
  }
  if (conta.limite_de_geracoes) {
    cabeca.append(el("span", "etiqueta", `questões: ${conta.geracoes}/${conta.limite_de_geracoes}`));
  }
  cartao.append(cabeca);

  const rodape = el("div", "questao__rodape");
  rodape.append(el("span", "questao__meta",
    conta.chaves.length ? `chaves guardadas: ${conta.chaves.join(", ")}` : "nenhuma chave guardada"));

  const acoes = el("div", "questao__acoes");
  const novaSenha = botaoConfirmado("Nova senha", async () => {
    try {
      const dados = await (await api(
        `/api/usuarios/${encodeURIComponent(conta.login)}/senha`, { method: "POST" },
      )).json();
      mostrarSenhaEntregue(conta.login, dados.senha_temporaria);
      carregarContas();
    } catch (erro) {
      avisar(`Não foi possível: ${erro.message}`, "erro");
    }
  });
  const banca = el("button", "botao botao--discreto",
    conta.usa_chave_do_servidor ? "Parar de bancar" : "Servidor banca");
  banca.addEventListener("click", () => ajustarConta(
    conta.login, { usa_chave_do_servidor: !conta.usa_chave_do_servidor },
    conta.usa_chave_do_servidor ? "O servidor não paga mais por esta conta." : "O servidor passa a bancar esta conta.",
  ));
  const papel = botaoConfirmado(conta.admin ? "Tirar admin" : "Tornar admin", () => ajustarConta(
    conta.login, { admin: !conta.admin }, "Papel atualizado.",
  ));
  const situacao = botaoConfirmado(conta.ativo ? "Desativar" : "Reativar", () => ajustarConta(
    conta.login, { ativo: !conta.ativo },
    conta.ativo ? `Conta de ${conta.nome} desativada.` : `Conta de ${conta.nome} reativada.`,
  ));
  const remover = botaoConfirmado("Remover", async () => {
    try {
      await api(`/api/usuarios/${encodeURIComponent(conta.login)}`, { method: "DELETE" });
      avisar(`Conta de ${conta.nome} removida. O banco de questões continua guardado.`, "ok");
      carregarContas();
    } catch (erro) {
      avisar(`Não foi possível remover: ${erro.message}`, "erro");
    }
  });
  acoes.append(novaSenha, banca, papel, situacao, remover);
  rodape.append(acoes);
  cartao.append(rodape);
  return cartao;
}

async function carregarContas() {
  const area = document.getElementById("lista-contas");
  try {
    const dados = await (await api("/api/usuarios")).json();
    area.replaceChildren();
    if (!dados.guarda_chaves) {
      area.append(el("p", "especificacao__aviso",
        "O servidor está sem a chave-mestra (QUESTOES_CHAVE_CIFRA), então as contas ainda " +
        "não conseguem guardar chave de API."));
    }
    if (!dados.usuarios.length) {
      const vazio = el("div", "vazio");
      vazio.append(el("p", "vazio__titulo", "Nenhuma conta ainda"));
      vazio.append(el("p", "vazio__texto", "Crie a primeira com o formulário acima."));
      area.append(vazio);
      return;
    }
    for (const conta of dados.usuarios) area.append(cartaoConta(conta));
  } catch (erro) {
    avisar(`Não foi possível carregar as contas: ${erro.message}`, "erro");
  }
}

document.getElementById("form-conta").addEventListener("submit", async (e) => {
  e.preventDefault();
  const login = document.getElementById("conta-login");
  const nome = document.getElementById("conta-nome");
  const banco = document.getElementById("conta-banco");
  try {
    const criada = await (await api("/api/usuarios", {
      method: "POST",
      body: JSON.stringify({
        login: login.value.trim(),
        nome: nome.value.trim(),
        banco: banco.value.trim() || null,
        admin: document.getElementById("conta-admin").checked,
        usa_chave_do_servidor: document.getElementById("conta-banca").checked,
      }),
    })).json();
    login.value = "";
    nome.value = "";
    banco.value = "";
    mostrarSenhaEntregue(criada.login, criada.senha_temporaria);
    carregarContas();
  } catch (erro) {
    avisar(`Não foi possível criar: ${erro.message}`, "erro");
  }
});
