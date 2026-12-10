"""API HTTP do gerador de questões (interface descrita no Capítulo 7 da dissertação).

A interface do professor é uma página web servida por este mesmo processo: não
há segundo servidor, não há passo de compilação, e o navegador conversa apenas
com `localhost`. A API é fina de propósito — toda a política de decisão continua
no Orquestrador, e todo o cálculo continua no núcleo simbólico.

Uma chamada a `/api/gerar` produz **uma** questão. A geração em lote é o cliente
repetindo a chamada: assim o professor vê cada questão chegar em vez de esperar
um bloco só, e nenhuma requisição fica pendurada por minutos.
"""

from __future__ import annotations

import os
import secrets
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import Response  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from questoes import config_app  # noqa: E402
from questoes.agentes import (  # noqa: E402
    CriticoDidatico, Gerador, Orquestrador, VerificadorSimbolico,
)
from questoes.banco import BancoQuestoes  # noqa: E402
from questoes.convites import DONO_LOCAL, Convites  # noqa: E402
from questoes.especificacao import (  # noqa: E402
    COMBINACOES_DESACONSELHADAS, Dificuldade, Especificacao, Formato, Garantia, Natureza,
    NivelBloom, Tema, carregar_contextos, carregar_habilidades,
)
from questoes.listas import para_docx, para_latex, para_markdown  # noqa: E402
from questoes.llm import criar_provedor  # noqa: E402
from questoes.modelos import AvaliacaoProfessor, ResultadoCiclo  # noqa: E402
from questoes.sincronizacao import PastaSincronizada  # noqa: E402
from questoes.usuarios import CifraIndisponivel, ErroDeConta, Usuarios  # noqa: E402

# A interface vive em `docs/` na raiz do repositório, não dentro de `sistema/`:
# é a pasta que o GitHub Pages publica. Assim existe uma cópia só, servida de
# dois jeitos — por este processo no uso local, e pelo Pages no uso remoto.
WEB = RAIZ.parent / "docs"
BANCO_PATH = RAIZ / "banco_questoes.db"
LOG_DIR = RAIZ / "logs"

ROTULO_TEMA = {
    "funcao_afim": "Função afim",
    "funcao_quadratica": "Função quadrática",
    "funcao_exponencial": "Função exponencial",
    "progressao_aritmetica": "Progressão aritmética (PA)",
    "progressao_geometrica": "Progressão geométrica (PG)",
    "funcao_logaritmica": "Função logarítmica",
    "funcao_trigonometrica": "Função trigonométrica (seno e cosseno)",
    "funcao_por_partes": "Função definida por várias sentenças",
}
ROTULO_NATUREZA = {"teorica": "Teórica", "aplicada": "Aplicada"}
ROTULO_FORMATO = {"discursiva": "Discursiva", "multipla_escolha": "Múltipla escolha"}
ROTULO_DIFICULDADE = {"basico": "Básico", "facil": "Fácil", "media": "Média", "dificil": "Difícil"}
# Escrito para quem dá aula, não para quem programa: o terceiro rótulo precisa
# ler como instrução, senão vira etiqueta decorativa.
ROTULO_GARANTIA = {
    "conferido": "Gabarito conferido",
    "conferido_em_parte": "Conferido em parte",
    "sem_conferencia": "Sem conferência automática — revise o gabarito",
}
ROTULO_DECISAO = {
    "aceita": "Aceita",
    "aceita_com_ajuste": "Aceita com ajuste",
    "recusada": "Recusada",
}

VARIAVEL_CHAVE = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
}
ROTULO_PROVEDOR = {
    "anthropic": "Anthropic (Claude)",
    "openai": "OpenAI",
    "gemini": "Google (Gemini)",
    "deepseek": "DeepSeek",
    "ollama": "Ollama (local, sem chave)",
}

# Sugestões de modelo por provedor, na ordem em que fazem sentido experimentar.
# Não validam nada: o campo é livre, e é assim que um modelo lançado depois
# entra sem mexer no código. A primeira linha de cada provedor é o padrão dele.
# Os quatro primeiros provedores são os braços de `plano_teste_modelos.md`.
MODELOS_SUGERIDOS = {
    "anthropic": ["claude-sonnet-5", "claude-haiku-4-5", "claude-opus-5"],
    "openai": ["gpt-4o-mini", "gpt-4.1-mini", "gpt-5-mini"],
    "gemini": ["gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-3.5-flash-lite"],
    "deepseek": ["deepseek-v4-flash", "deepseek-v4-pro"],
    "ollama": ["qwen2.5:14b", "phi4", "llama3.1:8b"],
}

app = FastAPI(title="Gerador de questões de Matemática", docs_url=None, redoc_url=None)
_banco = BancoQuestoes(BANCO_PATH)
_convites = Convites()
_usuarios = Usuarios()

# Quando a interface é servida pelo GitHub Pages, o navegador trata a API como
# outra origem e exige CORS. A lista vem da configuração e é vazia por padrão:
# liberar tudo permitiria que qualquer site chamasse esta API com um convite
# vazado. Só as origens que o dono declarar entram.
_origens = [
    o.strip() for o in config_app.carregar()["origens_permitidas"].split(",") if o.strip()
]
if _origens:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_origens,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=[
            "Content-Type", "X-Convite", "X-Sessao", "X-Chave-API", "X-Provedor", "X-Modelo",
            "X-Chave-Admin",
        ],
        expose_headers=["Content-Disposition"],  # a interface lê o nome do arquivo da lista
    )


# ------------------------------------------------------- quem está chamando
def _modo_compartilhado() -> bool:
    """Compartilhado assim que existir convite **ou** conta cadastrada."""
    return _convites.modo_compartilhado or _usuarios.modo_compartilhado


def _quem_da_conta(conta: dict) -> dict:
    return {
        "dono": conta["identificador"],
        "nome": conta["nome"],
        # `codigo` é a chave dos contadores (teto e cota). Na conta, é o login;
        # `origem` diz em qual dos dois registros procurar.
        "codigo": conta["login"],
        "origem": "usuario",
        "login": conta["login"],
        "admin": conta["admin"],
        "usa_chave_do_servidor": conta["usa_chave_do_servidor"],
        "compartilhado": True,
    }


def _identificar(x_convite, x_sessao, x_chave_api, x_provedor, x_modelo,
                 permitir_senha_temporaria: bool) -> dict:
    """Identifica o chamador e recolhe as credenciais que vieram com a requisição.

    Três portas, nesta ordem: sessão de conta (cabeçalho `X-Sessao`), convite
    (`X-Convite`) e, sem nenhum dos dois cadastrados, o modo local sem
    autenticação. A sessão vem primeiro porque quem tem conta e ainda guarda um
    convite antigo no navegador deve ser tratado pela conta.

    Para convites, a chave de API **viaja em cada requisição** e é usada e
    descartada. Para contas ela pode também estar guardada no servidor, cifrada
    (`usuarios.py`); o cabeçalho, quando vem, tem precedência.
    """
    if x_sessao:
        conta = _usuarios.identificar(x_sessao)
        if conta is None:
            raise HTTPException(status_code=401, detail="Sessão expirada. Entre de novo.")
        # Senha temporária passou pela mão de quem administra: até ser trocada,
        # a conta só alcança as rotas da própria conta. 428 e não 403 para a
        # página saber que a saída é o formulário de troca, não o bloqueio.
        if conta["trocar_senha"] and not permitir_senha_temporaria:
            raise HTTPException(
                status_code=428, detail="Troque a senha temporária antes de continuar."
            )
        quem = _quem_da_conta(conta)
    elif not _modo_compartilhado():
        quem = {"dono": DONO_LOCAL, "nome": "", "codigo": None, "origem": None,
                "usa_chave_do_servidor": False, "compartilhado": False}
    else:
        convite = _convites.identificar(x_convite)
        if convite is None:
            raise HTTPException(
                status_code=401,
                detail="Entre com o seu usuário e senha, ou abra o link de convite que recebeu.",
            )
        quem = {
            "dono": convite["identificador"],
            "nome": convite["nome"],
            "codigo": convite["codigo"],
            "origem": "convite",
            "usa_chave_do_servidor": bool(convite.get("usa_chave_do_servidor")),
            "compartilhado": True,
        }
    return {
        **quem,
        "chave": x_chave_api or None,
        "provedor": x_provedor or None,
        "modelo": x_modelo or None,
    }


def identificar(
    x_convite: str | None = Header(default=None),
    x_sessao: str | None = Header(default=None),
    x_chave_api: str | None = Header(default=None),
    x_provedor: str | None = Header(default=None),
    x_modelo: str | None = Header(default=None),
) -> dict:
    return _identificar(x_convite, x_sessao, x_chave_api, x_provedor, x_modelo, False)


def identificar_conta(
    x_sessao: str | None = Header(default=None),
) -> dict:
    """Só sessão de conta, e aceita senha temporária: é a porta para trocá-la."""
    if not x_sessao:
        raise HTTPException(status_code=401, detail="Entre com o seu usuário e senha.")
    return _identificar(None, x_sessao, None, None, None, True)


def _registro(quem: dict):
    """Onde ficam os contadores de quem chamou: na conta ou no convite."""
    return _usuarios if quem.get("origem") == "usuario" else _convites


def _provedor_e_modelo(quem: dict, cfg: dict) -> tuple[str, str | None]:
    """Qual provedor e qual modelo esta requisição usa.

    **O modelo pertence ao provedor.** `claude-sonnet-5` não significa nada para
    o Gemini, e mandá-lo assim mesmo só produz erro do serviço. Por isso o modelo
    guardado no servidor só vale quando o provedor pedido é o mesmo que ele
    configurou; trocando de provedor sem dizer o modelo, vale o padrão do
    provedor novo.

    Isto passou a importar quando a interface ganhou Gemini e DeepSeek: o
    provedor é escolha de quem usa (viaja no cabeçalho, por navegador) e o modelo
    era só do servidor, então em modo compartilhado bastava escolher outro
    provedor para receber um nome de modelo da família errada.
    """
    nome = quem["provedor"] or cfg["provedor"]
    if quem.get("modelo"):
        return nome, quem["modelo"]
    if nome == cfg["provedor"]:
        return nome, cfg["modelo"] or None
    return nome, None


def exigir_admin(
    x_chave_admin: str | None = Header(default=None),
    x_sessao: str | None = Header(default=None),
) -> None:
    """Portaria da administração (convites e contas).

    Duas chaves abrem: a sessão de uma conta de administração, ou a senha de
    administração do `config_local.json`, que continua valendo para quem
    administrava só convites. Exigida inclusive em modo local: quem administra
    pode criar acesso ao sistema. Sem nenhuma das duas configuradas, as rotas
    ficam fechadas --- é mais seguro impedir do que abrir por omissão.
    """
    if x_sessao:
        conta = _usuarios.identificar(x_sessao)
        if conta and conta["admin"] and not conta["trocar_senha"]:
            return
        if conta is None:
            raise HTTPException(status_code=401, detail="Sessão expirada. Entre de novo.")
        if conta["trocar_senha"]:
            raise HTTPException(
                status_code=428, detail="Troque a senha temporária antes de continuar."
            )
        raise HTTPException(status_code=403, detail="Esta conta não administra o sistema.")
    esperada = config_app.carregar()["chave_admin"]
    if not esperada:
        raise HTTPException(
            status_code=403,
            detail="Entre com uma conta de administração. A senha avulsa não está "
                   "configurada (python gerenciar_convites.py senha).",
        )
    # compare_digest: a comparação comum vaza o tamanho do prefixo correto pelo
    # tempo de resposta, o que permite descobrir a senha caractere a caractere.
    if not x_chave_admin or not secrets.compare_digest(x_chave_admin, esperada):
        raise HTTPException(status_code=401, detail="Senha de administração incorreta.")


# --------------------------------------------------------------------- infra
def _pasta(dono: str = DONO_LOCAL) -> PastaSincronizada:
    """Pasta do espelho. Em modo compartilhado, cada pessoa tem a sua subpasta."""
    raiz = config_app.carregar()["pasta_sincronizada"]
    if not raiz or dono == DONO_LOCAL:
        return PastaSincronizada(raiz)
    pasta = PastaSincronizada(Path(raiz).expanduser() / dono)
    if pasta.pasta.parent.is_dir():
        pasta.pasta.mkdir(exist_ok=True)
    return pasta


def _sincronizar(dono: str, questao_id: int | None = None) -> str | None:
    """Exporta a questão indicada e regrava o índice. Silencioso se não configurado.

    A sincronização é um espelho: falhar aqui não pode impedir o professor de
    salvar no banco, então o erro volta como aviso e não como exceção.
    """
    pasta = _pasta(dono)
    if not pasta.configurada:
        return None
    try:
        if questao_id is not None:
            resultado, avaliacao = _banco.obter(questao_id, dono=dono)
            pasta.exportar(questao_id, resultado, avaliacao)
        pasta.regravar_indice(_banco.registros(dono=dono))
        return None
    except (OSError, ValueError) as exc:
        return str(exc)


def _verificar_limite_de_geracoes(quem: dict) -> None:
    """Recusa a geração quando o convite já usou o teto de questões dele.

    Distinto da cota da chave do dono, e por isso vem antes dela: este teto vale
    **com qualquer chave**, inclusive a que a pessoa traz no navegador. É o
    combinado de quantas questões cada participante gera na pesquisa, não uma
    trava de gasto.

    Só verifica — quem conta é `_registrar_geracao`, depois de a chave estar
    resolvida. Contar aqui gastaria uma questão do teto numa geração que a
    autorização de chave ainda pode recusar com 402.
    """
    codigo = quem.get("codigo")
    if not codigo:
        return
    registro = _registro(quem)
    if registro.restantes(codigo) == 0:
        quem_e = "Esta conta" if quem.get("origem") == "usuario" else "Este convite"
        raise HTTPException(
            status_code=429,
            detail=f"{quem_e} já gerou as {registro.limite(codigo)} questões combinadas. "
                   "Peça mais a quem administra o sistema.",
        )


def _registrar_geracao(quem: dict) -> None:
    """Conta a questão no convite, depois de a geração estar autorizada."""
    codigo = quem.get("codigo")
    if codigo and _registro(quem).limite(codigo):
        _registro(quem).registrar_geracao(codigo)


def _autorizar_chave(quem: dict, provedor: str) -> str | None:
    """Decide **com que chave** esta geração vai ser paga, ou recusa a geração.

    O ponto sensível é a ausência de chave em modo compartilhado. Antes, a
    requisição seguia sem cabeçalho, `criar_provedor` recebia `api_key=None`, o
    SDK caía na variável de ambiente do servidor --- e o dono pagava a geração do
    convidado, sem aviso, sem registro e sem teto. A interface avisava que
    faltava chave, mas o aviso era texto: o botão continuava funcionando.

    Agora só há quatro saídas, nesta ordem: a pessoa traz a chave no cabeçalho;
    a conta dela tem chave guardada para este provedor; o convite ou a conta foi
    marcado com `usa_chave_do_servidor` e a geração é bancada dentro de uma
    cota; ou a geração é recusada com a razão dita. A chave guardada vem antes
    da banca para que o dono só pague quando a pessoa de fato não tem chave.
    """
    if provedor == "ollama":  # roda local, não tem chave nem custo
        return quem["chave"]
    if quem["chave"]:
        return quem["chave"]
    if not quem["compartilhado"]:
        return None  # uso individual: o SDK lê a variável de ambiente da máquina
    if quem.get("origem") == "usuario":
        guardada = _usuarios.chave(quem["login"], provedor)
        if guardada:
            return guardada

    if not quem["usa_chave_do_servidor"]:
        raise HTTPException(
            status_code=402,
            detail="Cadastre a sua chave de API em Configurações. Este acesso não "
                   "inclui gerações pagas por quem mantém o servidor.",
        )
    cfg = config_app.carregar()

    variavel = VARIAVEL_CHAVE.get(provedor)
    chave_do_dono = os.environ.get(variavel) if variavel else None
    if not chave_do_dono:
        raise HTTPException(
            status_code=402,
            detail=f"O servidor está configurado para bancar as gerações, mas "
                   f"{variavel} não está definida no ambiente dele.",
        )

    codigo = quem.get("codigo")
    registro = _registro(quem)
    cota = registro.cota(codigo, int(cfg["cota_por_convite"] or 0))
    if cota and codigo and registro.usos(codigo) >= cota:
        quem_e = "Esta conta" if quem.get("origem") == "usuario" else "Este convite"
        raise HTTPException(
            status_code=429,
            detail=f"{quem_e} já usou as {cota} gerações incluídas. "
                   "Informe a sua própria chave de API em Configurações para continuar.",
        )
    if codigo:  # conta mesmo sem teto: é o registro do gasto do dono
        registro.registrar_uso(codigo)
    return chave_do_dono


def _orquestrador(quem: dict, url: str | None, ao_progredir=None) -> Orquestrador:
    """Monta o ciclo com o provedor e a chave que vieram na requisição."""
    cfg = config_app.carregar()
    nome, modelo = _provedor_e_modelo(quem, cfg)
    provedor = criar_provedor(nome, modelo=modelo, api_key=quem["chave"], url=url or None)
    return Orquestrador(
        Gerador(provedor), VerificadorSimbolico(), CriticoDidatico(provedor),
        log_dir=LOG_DIR, ao_progredir=ao_progredir,
    )


# ------------------------------------------------------------------ opções
@app.get("/api/opcoes")
def opcoes() -> dict:
    """Tudo que o formulário precisa para se montar: enums rotulados e o catálogo BNCC."""
    habilidades = carregar_habilidades()
    return {
        "temas": [{"valor": t.value, "rotulo": ROTULO_TEMA[t.value]} for t in Tema],
        "bloom": [{"valor": n.value, "rotulo": n.value.capitalize()} for n in NivelBloom],
        "dificuldades": [
            {"valor": d.value, "rotulo": ROTULO_DIFICULDADE[d.value]} for d in Dificuldade
        ],
        "naturezas": [{"valor": n.value, "rotulo": ROTULO_NATUREZA[n.value]} for n in Natureza],
        "formatos": [{"valor": f.value, "rotulo": ROTULO_FORMATO[f.value]} for f in Formato],
        "decisoes": [{"valor": v, "rotulo": r} for v, r in ROTULO_DECISAO.items()],
        "garantias": [{"valor": g.value, "rotulo": ROTULO_GARANTIA[g.value]} for g in Garantia],
        # Sugestões de contexto, filtráveis por tema na interface: sem indicação,
        # o Gerador volta sempre ao contexto mais provável de cada tema.
        "contextos": carregar_contextos(),
        # O formulário monta os temas a partir da habilidade escolhida, e não o
        # contrário: por isso cada habilidade carrega seus temas, como eles se
        # combinam, o que a questão precisa cumprir e que níveis de Bloom os
        # verbos dela sugerem.
        # Pares dificuldade x Bloom que o formulário avisa (sem impedir).
        "combinacoes_desaconselhadas": [
            {"dificuldade": d, "bloom": b, "aviso": aviso}
            for (d, b), aviso in COMBINACOES_DESACONSELHADAS.items()
        ],
        "habilidades": [
            {
                "codigo": c,
                "descricao": h["descricao"],
                "temas": h["temas"],
                "relacao_temas": h["relacao_temas"],
                "bloom_sugerido": h["bloom_sugerido"],
                "exigencias": h["exigencias"],
                "verificabilidade_esperada": h["verificabilidade_esperada"],
                "razao_verificabilidade": h["razao_verificabilidade"],
            }
            for c, h in sorted(habilidades.items())
        ],
        # Provedor e modelo são escolha de quem usa, não do servidor: viajam por
        # requisição. A lista de modelos é sugestão, não validação --- qualquer
        # nome pode ser digitado, e é assim que um modelo novo entra sem release.
        "provedores": [
            {
                "valor": nome,
                "rotulo": ROTULO_PROVEDOR[nome],
                "modelos": modelos,
                "variavel_chave": VARIAVEL_CHAVE.get(nome),
            }
            for nome, modelos in MODELOS_SUGERIDOS.items()
        ],
    }


@app.get("/api/identificacao")
def identificacao() -> dict:
    """Quem mantém este servidor. **Aberto de propósito**, sem exigir convite.

    É a informação que a pessoa precisa *antes* de decidir se confia: ela verá
    esta tela justamente quando ainda não tem acesso, e vai digitar a própria
    chave de API aqui. Um endereço anônimo pedindo credencial é indistinguível
    de golpe --- e com razão.
    """
    cfg = config_app.carregar()
    return {
        "responsavel": cfg["responsavel"],
        "instituicao": cfg["instituicao"],
        "contato": cfg["contato"],
    }


@app.get("/api/estado")
def estado(quem: dict = Depends(identificar)) -> dict:
    """Situação do aplicativo: banco, credencial e pasta sincronizada."""
    cfg = config_app.carregar()
    provedor, modelo = _provedor_e_modelo(quem, cfg)
    variavel = VARIAVEL_CHAVE.get(provedor)
    pasta = _pasta(quem["dono"])
    # Em modo compartilhado a chave vem do navegador de cada pessoa; a variável
    # de ambiente do servidor só vale para o uso local.
    chave_do_ambiente = bool(variavel and os.environ.get(variavel))
    # Em modo compartilhado, a chave do ambiente só vale para os convites que o
    # dono marcou -- e aí dentro da cota de cada um.
    servidor_banca = (
        quem["usa_chave_do_servidor"] and chave_do_ambiente and quem["compartilhado"]
    )
    registro = _registro(quem)
    cota = registro.cota(quem.get("codigo"), int(cfg["cota_por_convite"] or 0))
    restantes = None
    if servidor_banca and cota and quem.get("codigo"):
        restantes = max(0, cota - registro.usos(quem["codigo"]))
    codigo = quem.get("codigo")
    questoes_restantes = registro.restantes(codigo) if codigo else None
    conta = None
    chave_guardada = False
    if quem.get("origem") == "usuario":
        chaves = _usuarios.chaves_guardadas(quem["login"])
        chave_guardada = any(c["provedor"] == provedor for c in chaves)
        conta = {"login": quem["login"], "admin": quem["admin"], "chaves": chaves}
    return {
        "total_no_banco": _banco.total(dono=quem["dono"]),
        # Teto de questões deste convite (com qualquer chave). `None` = sem teto.
        "questoes_restantes": questoes_restantes,
        "limite_de_geracoes": registro.limite(codigo) if codigo else 0,
        "provedor": provedor,
        # O modelo que esta requisição vai usar de fato, não o do servidor: em
        # modo compartilhado são coisas diferentes. Vazio = padrão do provedor.
        "modelo": modelo or "",
        "modelo_do_servidor": cfg["modelo"],
        "chave_presente": bool(quem["chave"])
        or chave_guardada
        or (not quem["compartilhado"] and chave_do_ambiente)
        or (servidor_banca and restantes != 0),
        "chave_guardada": chave_guardada,
        "servidor_banca": servidor_banca,
        "geracoes_restantes": restantes,
        "variavel_chave": variavel,
        "pasta_sincronizada": str(pasta.pasta) if pasta.configurada else "",
        "pasta_acessivel": pasta.configurada and pasta.pasta.is_dir(),
        "compartilhado": quem["compartilhado"],
        "nome": quem["nome"],
        # `usuario`, `convite` ou None (modo local). A página decide por aqui se
        # a chave vai para o servidor ou fica no navegador.
        "origem": quem.get("origem"),
        "conta": conta,
    }


class Configuracao(BaseModel):
    pasta_sincronizada: str | None = None
    provedor: str | None = None
    modelo: str | None = None
    responsavel: str | None = None
    instituicao: str | None = None
    contato: str | None = None


@app.post("/api/config")
def salvar_config(cfg: Configuracao, quem: dict = Depends(identificar)) -> dict:
    """Grava as preferências do servidor.

    Só no modo local. Estas preferências (pasta sincronizada, provedor padrão)
    são da máquina, não de quem está conectado: deixar um convidado alterá-las
    seria deixá-lo redirecionar o espelho do dono para outro lugar.
    """
    if quem["compartilhado"]:
        raise HTTPException(
            status_code=403,
            detail="As configurações do servidor só podem ser alteradas na máquina onde ele roda.",
        )
    gravaveis = {c: v for c, v in cfg.model_dump().items() if v is not None}
    if gravaveis:
        config_app.salvar(gravaveis)
    return estado(quem)


# ------------------------------------------------------------------ geração
class PedidoGeracao(BaseModel):
    habilidade_bncc: str
    # `tema` no singular continua aceito: a Especificação converte. Assim um
    # cliente antigo (ou um script da aluna) não quebra com a multisseleção.
    temas: list[Tema] | None = None
    tema: Tema | None = None
    nivel_bloom: NivelBloom
    dificuldade: Dificuldade
    natureza: Natureza
    formato: Formato
    contexto: str | None = None
    restricoes: str | None = None
    url_ollama: str | None = None


# ------------------------------------------------------ tarefas de geração
# Um ciclo real leva de 80 a 250 segundos. Proxies reversos derrubam requisições
# muito mais cedo que isso (a Cloudflare corta em 100s), e a falha cairia
# justamente nas questões que precisam de revisão --- as mais interessantes.
# Por isso a geração vira tarefa: o pedido volta na hora com um identificador e
# a interface pergunta o andamento. Cada requisição dura milissegundos.
_tarefas: dict[str, dict] = {}
_trava_tarefas = threading.Lock()
RETENCAO_TAREFAS = timedelta(hours=1)


def _limpar_tarefas() -> None:
    limite = datetime.now(timezone.utc) - RETENCAO_TAREFAS
    for chave in [c for c, t in _tarefas.items() if t["criada_em"] < limite]:
        del _tarefas[chave]


def _executar_ciclo(tarefa_id: str, spec: Especificacao, quem: dict, url: str | None) -> None:
    def progresso(evento: dict) -> None:
        with _trava_tarefas:
            if tarefa_id in _tarefas:
                _tarefas[tarefa_id]["progresso"] = evento

    try:
        orq = _orquestrador(quem, url, ao_progredir=progresso)
        resultado = orq.produzir(spec)
        with _trava_tarefas:
            _tarefas[tarefa_id].update(estado="concluida", resultado=resultado)
    except ModuleNotFoundError as exc:
        with _trava_tarefas:
            _tarefas[tarefa_id].update(
                estado="erro",
                detalhe=f"Falta instalar a biblioteca do provedor ({exc.name}).",
            )
    except Exception as exc:
        with _trava_tarefas:
            _tarefas[tarefa_id].update(estado="erro", detalhe=f"{type(exc).__name__}: {exc}")


@app.post("/api/gerar")
def gerar(pedido: PedidoGeracao, quem: dict = Depends(identificar)) -> dict:
    """Inicia um ciclo e devolve o identificador para acompanhar."""
    campos = pedido.model_dump(exclude={"url_ollama", "tema", "temas"})
    temas = pedido.temas or ([pedido.tema] if pedido.tema else [])
    if not temas:
        raise HTTPException(status_code=422, detail="Escolha ao menos um tema da habilidade.")
    try:
        spec = Especificacao(**campos, temas=temas)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Resolvido aqui, e não dentro da thread: lá o 402 viraria "tarefa com erro"
    # e a cota seria contada mesmo quando a geração fosse recusada.
    provedor = quem["provedor"] or config_app.carregar()["provedor"]
    _verificar_limite_de_geracoes(quem)
    quem = {**quem, "chave": _autorizar_chave(quem, provedor)}
    _registrar_geracao(quem)

    tarefa_id = uuid4().hex
    with _trava_tarefas:
        _limpar_tarefas()
        _tarefas[tarefa_id] = {
            "dono": quem["dono"],
            "estado": "executando",
            "progresso": {"iteracao": 1, "etapa": "gerando"},
            "resultado": None,
            "detalhe": None,
            "criada_em": datetime.now(timezone.utc),
        }

    threading.Thread(
        target=_executar_ciclo, args=(tarefa_id, spec, quem, pedido.url_ollama), daemon=True
    ).start()
    return {"tarefa": tarefa_id}


@app.get("/api/gerar/{tarefa_id}")
def acompanhar(tarefa_id: str, quem: dict = Depends(identificar)) -> dict:
    """Andamento da tarefa. O resultado vem junto quando ela termina."""
    with _trava_tarefas:
        tarefa = _tarefas.get(tarefa_id)
        if tarefa is None or tarefa["dono"] != quem["dono"]:
            raise HTTPException(status_code=404, detail="Tarefa não encontrada.")
        # A tarefa **não** é apagada ao ser lida. GET precisa ser idempotente:
        # proxies repetem requisições, e apagar na primeira leitura faria a
        # segunda devolver 404 --- perdendo um ciclo já concluído e pago. A
        # limpeza é por tempo (RETENCAO_TAREFAS), na criação da próxima.
        return {
            "estado": tarefa["estado"],
            "progresso": tarefa["progresso"],
            "detalhe": tarefa["detalhe"],
            "resultado": tarefa["resultado"],
        }


# -------------------------------------------------------------------- banco
@app.post("/api/banco")
def salvar_no_banco(resultado: ResultadoCiclo, quem: dict = Depends(identificar)) -> dict:
    """Guarda o ciclo aprovado e espelha na pasta sincronizada."""
    try:
        questao_id = _banco.salvar(resultado, dono=quem["dono"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "id": questao_id,
        "aviso_sincronizacao": _sincronizar(quem["dono"], questao_id),
    }


@app.get("/api/banco")
def listar_banco(
    tema: str | None = None,
    dificuldade: str | None = None,
    garantia: str | None = None,
    quem: dict = Depends(identificar),
) -> list[dict]:
    """Questões curadas de quem está conectado, da mais recente para a mais antiga."""
    registros = []
    for reg in reversed(_banco.registros(dono=quem["dono"])):
        # Basta ser um dos temas: uma questão que articula PA e função afim
        # aparece no filtro de qualquer um dos dois.
        if tema and tema not in reg["temas"]:
            continue
        if dificuldade and reg["dificuldade"] != dificuldade:
            continue
        if garantia and reg["garantia"] != garantia:
            continue
        questao = reg.pop("questao")
        registros.append({**reg, "questao": questao.model_dump(mode="json")})
    return registros


@app.post("/api/banco/{questao_id}/avaliacao")
def avaliar(
    questao_id: int, avaliacao: AvaliacaoProfessor, quem: dict = Depends(identificar)
) -> dict:
    """Registra o julgamento do professor e atualiza o espelho na nuvem."""
    try:
        _banco.avaliar(questao_id, avaliacao, dono=quem["dono"])
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "id": questao_id,
        "aviso_sincronizacao": _sincronizar(quem["dono"], questao_id),
    }


# ---------------------------------------------------------------- convites
class PedidoConvite(BaseModel):
    nome: str
    # Falso por padrão: bancar as gerações de alguém é ato deliberado.
    usa_chave_do_servidor: bool = False


def _link(codigo: str, cfg: dict, origem: str = "") -> str:
    """Link pronto para enviar.

    Com `endereco_frontend` configurado, a interface está publicada noutro lugar
    (o GitHub Pages) e é para lá que o link aponta. Sem ele, quem serve a
    interface é este mesmo processo — então o endereço certo é o da própria
    requisição, e não um caminho solto que ninguém consegue abrir.
    """
    base = cfg["endereco_frontend"].rstrip("/") or origem.rstrip("/")
    return f"{base}/?convite={codigo}" if base else f"?convite={codigo}"


@app.get("/api/convites", dependencies=[Depends(exigir_admin)])
def listar_convites(request: Request) -> dict:
    cfg = config_app.carregar()
    origem = str(request.base_url)
    return {
        "convites": [
            {
                **c,
                "link": _link(c["codigo"], cfg, origem),
                "cota": _convites.cota(c["codigo"], int(cfg["cota_por_convite"] or 0)),
            }
            for c in _convites.listar()
        ],
        "publicacao_automatica": bool(cfg["repositorio_frontend"]) or bool(cfg["endereco_api"]),
    }


@app.post("/api/convites", dependencies=[Depends(exigir_admin)])
def criar_convite(pedido: PedidoConvite, request: Request) -> dict:
    """Cria um convite. Nomes iguais compartilham o mesmo banco, de propósito."""
    nome = pedido.nome.strip()
    if not nome:
        raise HTTPException(status_code=422, detail="Informe o nome da pessoa.")
    convite = _convites.criar(nome, pedido.usa_chave_do_servidor)
    return {**convite, "link": _link(convite["codigo"], config_app.carregar(), str(request.base_url))}


@app.delete("/api/convites/{codigo}", dependencies=[Depends(exigir_admin)])
def remover_convite(codigo: str) -> dict:
    """Revoga o acesso. O banco da pessoa continua guardado."""
    if not _convites.remover(codigo):
        raise HTTPException(status_code=404, detail="Convite não encontrado.")
    return {"removido": codigo}


# ------------------------------------------------------------------ sessões
class PedidoEntrada(BaseModel):
    login: str
    senha: str


def _resposta_da_conta(conta: dict) -> dict:
    return {
        "login": conta["login"],
        "nome": conta["nome"],
        "admin": conta["admin"],
        "trocar_senha": conta["trocar_senha"],
        "chaves": _usuarios.chaves_guardadas(conta["login"]),
    }


@app.post("/api/sessao")
def entrar(pedido: PedidoEntrada) -> dict:
    """Confere usuário e senha e devolve o token da sessão.

    O token só aparece aqui, uma vez: o servidor guarda o hash dele.
    """
    try:
        token, conta = _usuarios.entrar(pedido.login, pedido.senha)
    except ErroDeConta as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    return {"sessao": token, "conta": _resposta_da_conta(conta)}


@app.delete("/api/sessao")
def sair(x_sessao: str | None = Header(default=None)) -> dict:
    if x_sessao:
        _usuarios.sair(x_sessao)
    return {"saiu": True}


# -------------------------------------------------------------- a própria conta
@app.get("/api/conta")
def minha_conta(quem: dict = Depends(identificar_conta)) -> dict:
    return _resposta_da_conta(_usuarios.obter(quem["login"]))


class PedidoTrocaSenha(BaseModel):
    atual: str
    nova: str


@app.post("/api/conta/senha")
def trocar_minha_senha(pedido: PedidoTrocaSenha, quem: dict = Depends(identificar_conta)) -> dict:
    """Troca a senha e devolve uma sessão nova: as outras caem todas."""
    try:
        token = _usuarios.trocar_senha(quem["login"], pedido.atual, pedido.nova)
    except ErroDeConta as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"sessao": token, "conta": _resposta_da_conta(_usuarios.obter(quem["login"]))}


class PedidoChave(BaseModel):
    provedor: str
    chave: str


@app.post("/api/conta/chaves")
def guardar_minha_chave(pedido: PedidoChave, quem: dict = Depends(identificar)) -> dict:
    """Guarda, cifrada, a chave de API da conta para um provedor.

    A chave entra e não volta: as respostas trazem só os quatro últimos
    caracteres, o bastante para a pessoa reconhecer qual chave está lá.
    """
    if quem.get("origem") != "usuario":
        raise HTTPException(
            status_code=403,
            detail="Só contas guardam chave no servidor. Com convite, a chave fica no navegador.",
        )
    if pedido.provedor not in VARIAVEL_CHAVE:
        raise HTTPException(status_code=422, detail=f"Provedor sem chave: {pedido.provedor}")
    try:
        _usuarios.guardar_chave(quem["login"], pedido.provedor, pedido.chave)
    except CifraIndisponivel as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ErroDeConta as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"chaves": _usuarios.chaves_guardadas(quem["login"])}


@app.delete("/api/conta/chaves/{provedor}")
def apagar_minha_chave(provedor: str, quem: dict = Depends(identificar)) -> dict:
    if quem.get("origem") != "usuario":
        raise HTTPException(status_code=403, detail="Só contas guardam chave no servidor.")
    _usuarios.apagar_chave(quem["login"], provedor)
    return {"chaves": _usuarios.chaves_guardadas(quem["login"])}


# ------------------------------------------------------- contas (administração)
class PedidoConta(BaseModel):
    login: str
    nome: str
    admin: bool = False
    # Banco de questões. Vazio = derivado do nome, como nos convites; preencher
    # com o identificador de um convite faz a conta herdar aquele banco.
    banco: str | None = None
    usa_chave_do_servidor: bool = False
    cota_da_chave_do_servidor: int | None = None


class AjusteConta(BaseModel):
    nome: str | None = None
    admin: bool | None = None
    ativo: bool | None = None
    usa_chave_do_servidor: bool | None = None
    limite_de_geracoes: int | None = None
    # A cota distingue "não mexer" de "voltar à global" (None explícito).
    cota_da_chave_do_servidor: int | None = None
    mudar_cota: bool = False


@app.get("/api/usuarios", dependencies=[Depends(exigir_admin)])
def listar_contas() -> dict:
    cfg = config_app.carregar()
    padrao = int(cfg["cota_por_convite"] or 0)
    return {
        "usuarios": [
            {**u, "cota": _usuarios.cota(u["login"], padrao)} for u in _usuarios.listar()
        ],
        "guarda_chaves": bool(os.environ.get("QUESTOES_CHAVE_CIFRA")),
    }


@app.post("/api/usuarios", dependencies=[Depends(exigir_admin)])
def criar_conta(pedido: PedidoConta) -> dict:
    """Cria a conta com senha temporária, devolvida uma única vez."""
    try:
        conta, senha = _usuarios.criar(
            pedido.login, pedido.nome, admin=pedido.admin,
            identificador=(pedido.banco or "").strip() or None,
            usa_chave_do_servidor=pedido.usa_chave_do_servidor,
            cota=pedido.cota_da_chave_do_servidor,
        )
    except ErroDeConta as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {**conta, "senha_temporaria": senha}


@app.post("/api/usuarios/{login}", dependencies=[Depends(exigir_admin)])
def ajustar_conta(login: str, ajuste: AjusteConta) -> dict:
    campos = ajuste.model_dump(exclude={"mudar_cota", "cota_da_chave_do_servidor"})
    if ajuste.mudar_cota:
        campos["cota_da_chave_do_servidor"] = ajuste.cota_da_chave_do_servidor
    try:
        conta = _usuarios.atualizar(login, **campos)
    except ErroDeConta as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if conta is None:
        raise HTTPException(status_code=404, detail="Conta não encontrada.")
    return conta


@app.post("/api/usuarios/{login}/senha", dependencies=[Depends(exigir_admin)])
def redefinir_senha(login: str) -> dict:
    """Sorteia senha temporária nova. Derruba as sessões abertas da conta."""
    from questoes.usuarios import senha_temporaria
    senha = senha_temporaria()
    try:
        _usuarios.definir_senha(login, senha, temporaria=True)
    except ErroDeConta as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"login": login, "senha_temporaria": senha}


@app.delete("/api/usuarios/{login}", dependencies=[Depends(exigir_admin)])
def remover_conta(login: str) -> dict:
    """Apaga a conta, as sessões e as chaves guardadas. O banco continua."""
    try:
        removida = _usuarios.remover(login)
    except ErroDeConta as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not removida:
        raise HTTPException(status_code=404, detail="Conta não encontrada.")
    return {"removido": login}


# -------------------------------------------------------------------- lista
class PedidoLista(BaseModel):
    titulo: str = "Lista de exercícios"
    ids: list[int] = []
    com_gabarito: bool = False
    formato_arquivo: str = "markdown"  # markdown | latex | docx


_TIPOS = {
    "markdown": ("text/markdown; charset=utf-8", "md"),
    "latex": ("application/x-tex; charset=utf-8", "tex"),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"
    ),
}


@app.post("/api/lista")
def montar_lista(
    pedido: PedidoLista = Body(...), quem: dict = Depends(identificar)
) -> Response:
    """Monta a lista com as questões escolhidas e devolve o arquivo."""
    if pedido.formato_arquivo not in _TIPOS:
        raise HTTPException(status_code=422, detail=f"Formato desconhecido: {pedido.formato_arquivo}")
    if not pedido.ids:
        raise HTTPException(status_code=422, detail="Escolha ao menos uma questão para a lista.")

    por_id = {reg["id"]: reg["questao"] for reg in _banco.registros(dono=quem["dono"])}
    faltando = [i for i in pedido.ids if i not in por_id]
    if faltando:
        raise HTTPException(status_code=404, detail=f"Questões não encontradas: {faltando}")
    questoes = [por_id[i] for i in pedido.ids]  # respeita a ordem escolhida

    tipo, extensao = _TIPOS[pedido.formato_arquivo]
    if pedido.formato_arquivo == "docx":
        try:
            corpo: bytes = para_docx(pedido.titulo, questoes, pedido.com_gabarito)
        except ModuleNotFoundError as exc:
            raise HTTPException(
                status_code=503,
                detail="Falta instalar a biblioteca python-docx para exportar em Word.",
            ) from exc
    else:
        gerar_texto = para_markdown if pedido.formato_arquivo == "markdown" else para_latex
        corpo = gerar_texto(pedido.titulo, questoes, pedido.com_gabarito).encode("utf-8")

    sufixo = "professor" if pedido.com_gabarito else "aluno"
    return Response(
        content=corpo,
        media_type=tipo,
        headers={"Content-Disposition": f'attachment; filename="lista-{sufixo}.{extensao}"'},
    )


# ----------------------------------------------------------------- interface
# Montado na raiz e por último: as rotas /api/* acima têm precedência, e os
# arquivos ficam acessíveis por caminho relativo (app.css, app.js) — os mesmos
# que o GitHub Pages usa, o que permite uma cópia só da interface.
app.mount("/", StaticFiles(directory=WEB, html=True), name="interface")
