"""Contas com usuário e senha, ao lado dos convites.

O convite identifica quem tem o link; a conta identifica quem sabe a senha. As
duas portas convivem: convite continua sendo o jeito de dar acesso rápido a um
convidado de teste, e conta é o jeito de quem usa o sistema de forma contínua,
com a chave de API guardada no servidor em vez de no navegador.

Três decisões que não são óbvias:

- **Só o administrador cria contas.** O endereço é público; cadastro aberto
  deixaria qualquer pessoa da internet criar acesso e banco próprios.
- **A senha nunca é guardada, só o hash** (`scrypt`, da biblioteca padrão), e a
  sessão também: o que fica no banco é o SHA-256 do token. Um vazamento de
  `usuarios.db` não dá acesso a conta nenhuma.
- **A chave de API é guardada cifrada** (Fernet, AES + HMAC) com uma chave-mestra
  que vive no ambiente (`QUESTOES_CHAVE_CIFRA`), nunca no banco. Sem a mestra, o
  servidor recusa guardar chaves em vez de gravá-las em claro; perder a mestra
  só obriga cada pessoa a cadastrar a chave de novo.

**O arquivo só nasce quando a primeira conta é criada.** É o mesmo contrato do
`convites.json`: a existência do arquivo liga o modo compartilhado. Criar o
banco ao importar o módulo tiraria do modo local toda instalação individual.

As contas expõem a mesma interface de contagem dos convites (`limite`,
`geracoes`, `restantes`, `registrar_geracao`, `cota`, `usos`, `registrar_uso`),
com o login no lugar do código: a política de teto e de cota da API trata as
duas portas pelo mesmo caminho.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from questoes.convites import identificador_de

RAIZ = Path(__file__).resolve().parents[2]
ARQUIVO = RAIZ / "usuarios.db"

VARIAVEL_CIFRA = "QUESTOES_CHAVE_CIFRA"
DURACAO_SESSAO = timedelta(days=30)
TAMANHO_MINIMO_SENHA = 8
LOGIN_VALIDO = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")

# scrypt com n=2**14, r=8 é o piso recomendado para senhas interativas: ~50 ms
# por tentativa, o que torna força bruta offline cara sem pesar no login.
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS usuarios (
    login TEXT PRIMARY KEY,
    nome TEXT NOT NULL,
    identificador TEXT NOT NULL,
    senha_hash TEXT NOT NULL,
    admin INTEGER NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1,
    trocar_senha INTEGER NOT NULL DEFAULT 1,
    usa_chave_do_servidor INTEGER NOT NULL DEFAULT 0,
    cota_da_chave_do_servidor INTEGER,
    usos_da_chave_do_servidor INTEGER NOT NULL DEFAULT 0,
    limite_de_geracoes INTEGER NOT NULL DEFAULT 0,
    geracoes INTEGER NOT NULL DEFAULT 0,
    criado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessoes (
    token_hash TEXT PRIMARY KEY,
    login TEXT NOT NULL REFERENCES usuarios(login) ON DELETE CASCADE,
    criada_em TEXT NOT NULL,
    expira_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chaves (
    login TEXT NOT NULL REFERENCES usuarios(login) ON DELETE CASCADE,
    provedor TEXT NOT NULL,
    cifrada TEXT NOT NULL,
    final TEXT NOT NULL,
    atualizada_em TEXT NOT NULL,
    PRIMARY KEY (login, provedor)
);
"""

_CAMPOS_PUBLICOS = (
    "login", "nome", "identificador", "admin", "ativo", "trocar_senha",
    "usa_chave_do_servidor", "cota_da_chave_do_servidor", "usos_da_chave_do_servidor",
    "limite_de_geracoes", "geracoes", "criado_em",
)


class ErroDeConta(ValueError):
    """Pedido recusado por regra da conta (login repetido, senha curta...)."""


class CifraIndisponivel(RuntimeError):
    """Não há chave-mestra no ambiente, ou falta a biblioteca de criptografia."""


def _agora() -> datetime:
    return datetime.now(timezone.utc)


def _iso(momento: datetime) -> str:
    return momento.isoformat(timespec="seconds")


# ------------------------------------------------------------------ senhas
def hash_senha(senha: str) -> str:
    sal = secrets.token_bytes(16)
    derivada = hashlib.scrypt(senha.encode("utf-8"), salt=sal, dklen=32, **_SCRYPT)
    return "scrypt${n}${r}${p}${sal}${hash}".format(
        **_SCRYPT,
        sal=base64.b64encode(sal).decode(),
        hash=base64.b64encode(derivada).decode(),
    )


def conferir_senha(senha: str, guardado: str) -> bool:
    try:
        esquema, n, r, p, sal, esperado = guardado.split("$")
    except ValueError:
        return False
    if esquema != "scrypt":
        return False
    derivada = hashlib.scrypt(
        senha.encode("utf-8"), salt=base64.b64decode(sal), dklen=32,
        n=int(n), r=int(r), p=int(p),
    )
    return hmac.compare_digest(derivada, base64.b64decode(esperado))


# Conferido quando o login não existe, para a resposta levar o mesmo tempo que
# uma senha errada: sem isso, o tempo de resposta diria quais logins existem.
_HASH_FANTASMA = hash_senha(secrets.token_urlsafe(16))


def senha_temporaria() -> str:
    """Legível ao ditar: sem 0/O e 1/l, em três blocos."""
    alfabeto = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(alfabeto) for _ in range(4)) for _ in range(3))


def _validar_senha(senha: str) -> None:
    if len(senha) < TAMANHO_MINIMO_SENHA:
        raise ErroDeConta(f"A senha precisa de ao menos {TAMANHO_MINIMO_SENHA} caracteres.")


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------- cifra
def _fernet():
    mestra = os.environ.get(VARIAVEL_CIFRA, "").strip()
    if not mestra:
        raise CifraIndisponivel(
            f"O servidor não tem {VARIAVEL_CIFRA} definida, então não guarda chaves de API. "
            "Gere uma com: python gerenciar_usuarios.py chave-mestra"
        )
    try:
        from cryptography.fernet import Fernet
    except ModuleNotFoundError as exc:
        raise CifraIndisponivel(
            "Falta instalar a biblioteca cryptography para guardar chaves de API."
        ) from exc
    try:
        return Fernet(mestra.encode())
    except ValueError as exc:
        raise CifraIndisponivel(f"{VARIAVEL_CIFRA} não é uma chave Fernet válida.") from exc


def gerar_chave_mestra() -> str:
    from cryptography.fernet import Fernet
    return Fernet.generate_key().decode()


# ------------------------------------------------------------------ contas
class Usuarios:
    def __init__(self, caminho: Path | str = ARQUIVO):
        self.caminho = Path(caminho)
        self._trava = threading.Lock()
        # Tentativas de login erradas por login, só em memória: reiniciar o
        # serviço zera, e tudo bem --- o objetivo é frear quem chuta em série.
        self._falhas: dict[str, list[datetime]] = {}

    @property
    def modo_compartilhado(self) -> bool:
        """Mesmo contrato do `convites.json`: vale a existência do arquivo."""
        return self.caminho.exists()

    def _conectar(self, criar: bool = False) -> sqlite3.Connection | None:
        if not criar and not self.caminho.exists():
            return None
        conexao = sqlite3.connect(self.caminho, timeout=10)
        conexao.row_factory = sqlite3.Row
        conexao.execute("PRAGMA foreign_keys = ON")
        conexao.executescript(_ESQUEMA)
        if criar:
            # O arquivo guarda hashes e chaves cifradas: nada legível, mas não há
            # razão para outro usuário da máquina ler.
            os.chmod(self.caminho, 0o600)
        return conexao

    def _linha(self, login: str) -> dict | None:
        conexao = self._conectar()
        if conexao is None:
            return None
        with conexao:
            linha = conexao.execute(
                "SELECT * FROM usuarios WHERE login = ?", (login,)
            ).fetchone()
        conexao.close()
        return dict(linha) if linha else None

    @staticmethod
    def _publico(linha: dict) -> dict:
        dados = {c: linha[c] for c in _CAMPOS_PUBLICOS}
        for campo in ("admin", "ativo", "trocar_senha", "usa_chave_do_servidor"):
            dados[campo] = bool(dados[campo])
        return dados

    # -------------------------------------------------------------- cadastro
    def criar(self, login: str, nome: str, senha: str | None = None, *,
              admin: bool = False, identificador: str | None = None,
              usa_chave_do_servidor: bool = False, cota: int | None = None) -> tuple[dict, str]:
        """Cria a conta e devolve (conta, senha inicial).

        Sem senha, sorteia uma temporária. Em todo caso a conta nasce pedindo
        troca: a senha inicial passou pela mão de quem administra.

        `identificador` é o banco de questões. O padrão é derivado do nome,
        como nos convites, e é por ele que uma conta herda o banco de quem já
        usava o sistema por convite.
        """
        login = login.strip().lower()
        nome = nome.strip()
        if not LOGIN_VALIDO.match(login):
            raise ErroDeConta(
                "Login inválido: use de 2 a 32 letras minúsculas, números, ponto, hífen ou "
                "sublinhado, começando por letra ou número."
            )
        if not nome:
            raise ErroDeConta("Informe o nome da pessoa.")
        senha = senha or senha_temporaria()
        _validar_senha(senha)
        banco = identificador_de(identificador) if identificador else identificador_de(nome)
        with self._trava:
            conexao = self._conectar(criar=True)
            try:
                with conexao:
                    conexao.execute(
                        "INSERT INTO usuarios (login, nome, identificador, senha_hash, admin, "
                        "usa_chave_do_servidor, cota_da_chave_do_servidor, criado_em) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (login, nome, banco, hash_senha(senha), int(admin),
                         int(usa_chave_do_servidor), None if cota is None else max(0, int(cota)),
                         _iso(_agora())),
                    )
            except sqlite3.IntegrityError as exc:
                raise ErroDeConta(f"Já existe uma conta com o login '{login}'.") from exc
            finally:
                conexao.close()
        return self.obter(login), senha

    def obter(self, login: str) -> dict | None:
        linha = self._linha(login)
        return self._publico(linha) if linha else None

    def listar(self) -> list[dict]:
        conexao = self._conectar()
        if conexao is None:
            return []
        with conexao:
            linhas = conexao.execute("SELECT * FROM usuarios ORDER BY nome").fetchall()
            chaves = conexao.execute("SELECT login, provedor FROM chaves").fetchall()
        conexao.close()
        por_login: dict[str, list[str]] = {}
        for c in chaves:
            por_login.setdefault(c["login"], []).append(c["provedor"])
        return [
            {**self._publico(dict(l)), "chaves": sorted(por_login.get(l["login"], []))}
            for l in linhas
        ]

    def atualizar(self, login: str, **campos) -> dict | None:
        """Ajusta papel, situação, banca e tetos. Campos `None` ficam como estão."""
        permitidos = {
            "nome": str, "admin": int, "ativo": int, "usa_chave_do_servidor": int,
            "limite_de_geracoes": int, "geracoes": int, "usos_da_chave_do_servidor": int,
        }
        mudancas = {c: permitidos[c](v) for c, v in campos.items()
                    if c in permitidos and v is not None}
        for c in ("limite_de_geracoes", "geracoes", "usos_da_chave_do_servidor"):
            if c in mudancas:
                mudancas[c] = max(0, mudancas[c])
        # A cota aceita `None` de propósito ("volta à global"), então tem marcador próprio.
        if "cota_da_chave_do_servidor" in campos:
            cota = campos["cota_da_chave_do_servidor"]
            mudancas["cota_da_chave_do_servidor"] = None if cota is None else max(0, int(cota))
        if not mudancas:
            return self.obter(login)
        with self._trava:
            conexao = self._conectar()
            if conexao is None:
                return None
            try:
                with conexao:
                    if self._ultimo_admin_sairia(conexao, login, mudancas):
                        raise ErroDeConta("Esta é a única conta de administração ativa.")
                    atribuicoes = ", ".join(f"{c} = ?" for c in mudancas)
                    cursor = conexao.execute(
                        f"UPDATE usuarios SET {atribuicoes} WHERE login = ?",
                        (*mudancas.values(), login),
                    )
                    if mudancas.get("ativo") == 0:
                        conexao.execute("DELETE FROM sessoes WHERE login = ?", (login,))
            finally:
                conexao.close()
        return self.obter(login) if cursor.rowcount else None

    @staticmethod
    def _ultimo_admin_sairia(conexao, login: str, mudancas: dict) -> bool:
        """Impede tirar o papel (ou a conta) do último administrador ativo.

        Sem isso, um clique errado na página deixa o sistema sem ninguém que
        possa criar ou destravar contas, e a saída passa a ser a linha de comando.
        """
        if mudancas.get("admin", 1) and mudancas.get("ativo", 1):
            return False
        outros = conexao.execute(
            "SELECT COUNT(*) FROM usuarios WHERE admin = 1 AND ativo = 1 AND login != ?",
            (login,),
        ).fetchone()[0]
        alvo = conexao.execute(
            "SELECT admin, ativo FROM usuarios WHERE login = ?", (login,)
        ).fetchone()
        return bool(alvo and alvo["admin"] and alvo["ativo"] and outros == 0)

    def remover(self, login: str) -> bool:
        """Apaga conta, sessões e chaves. O banco de questões continua guardado."""
        with self._trava:
            conexao = self._conectar()
            if conexao is None:
                return False
            try:
                with conexao:
                    if self._ultimo_admin_sairia(conexao, login, {"ativo": 0}):
                        raise ErroDeConta("Esta é a única conta de administração ativa.")
                    cursor = conexao.execute("DELETE FROM usuarios WHERE login = ?", (login,))
            finally:
                conexao.close()
        return bool(cursor.rowcount)

    # --------------------------------------------------------------- senhas
    def definir_senha(self, login: str, nova: str, *, temporaria: bool) -> None:
        """Grava a senha e derruba todas as sessões da conta.

        Derrubar é o ponto: quem troca a senha porque desconfia de alguém quer
        que esse alguém saia agora, não daqui a trinta dias.
        """
        _validar_senha(nova)
        with self._trava:
            conexao = self._conectar()
            if conexao is None:
                raise ErroDeConta("Conta não encontrada.")
            with conexao:
                cursor = conexao.execute(
                    "UPDATE usuarios SET senha_hash = ?, trocar_senha = ? WHERE login = ?",
                    (hash_senha(nova), int(temporaria), login),
                )
                conexao.execute("DELETE FROM sessoes WHERE login = ?", (login,))
            conexao.close()
        if not cursor.rowcount:
            raise ErroDeConta("Conta não encontrada.")

    def trocar_senha(self, login: str, atual: str, nova: str) -> str:
        """Troca pela própria pessoa; devolve uma sessão nova para ela seguir."""
        linha = self._linha(login)
        if not linha or not conferir_senha(atual, linha["senha_hash"]):
            raise ErroDeConta("A senha atual não confere.")
        if nova == atual:
            raise ErroDeConta("A senha nova precisa ser diferente da atual.")
        self.definir_senha(login, nova, temporaria=False)
        return self._abrir_sessao(login)

    # -------------------------------------------------------------- sessões
    MAXIMO_FALHAS = 5
    JANELA_FALHAS = timedelta(minutes=10)

    def _bloqueado(self, login: str) -> bool:
        limite = _agora() - self.JANELA_FALHAS
        recentes = [t for t in self._falhas.get(login, []) if t > limite]
        self._falhas[login] = recentes
        return len(recentes) >= self.MAXIMO_FALHAS

    def entrar(self, login: str, senha: str) -> tuple[str, dict]:
        """Confere a senha e abre uma sessão. Devolve (token, conta).

        A mensagem de recusa é a mesma para login inexistente, senha errada e
        conta desativada: diferenciá-las diria a quem chuta quais logins existem.
        """
        login = (login or "").strip().lower()
        if self._bloqueado(login):
            raise ErroDeConta(
                "Muitas tentativas erradas para esta conta. Espere alguns minutos."
            )
        linha = self._linha(login)
        valida = conferir_senha(senha or "", linha["senha_hash"] if linha else _HASH_FANTASMA)
        if not linha or not valida or not linha["ativo"]:
            self._falhas.setdefault(login, []).append(_agora())
            raise ErroDeConta("Usuário ou senha incorretos.")
        self._falhas.pop(login, None)
        return self._abrir_sessao(login), self._publico(linha)

    def _abrir_sessao(self, login: str) -> str:
        token = secrets.token_urlsafe(32)
        agora = _agora()
        with self._trava:
            conexao = self._conectar()
            with conexao:
                # Faxina na entrada: sessões vencidas não têm outro momento de sair.
                conexao.execute("DELETE FROM sessoes WHERE expira_em < ?", (_iso(agora),))
                conexao.execute(
                    "INSERT INTO sessoes (token_hash, login, criada_em, expira_em) "
                    "VALUES (?, ?, ?, ?)",
                    (_hash_token(token), login, _iso(agora), _iso(agora + DURACAO_SESSAO)),
                )
            conexao.close()
        return token

    def identificar(self, token: str | None) -> dict | None:
        """Conta dona de uma sessão válida, ou None."""
        if not token:
            return None
        conexao = self._conectar()
        if conexao is None:
            return None
        with conexao:
            linha = conexao.execute(
                "SELECT u.* FROM sessoes s JOIN usuarios u ON u.login = s.login "
                "WHERE s.token_hash = ? AND s.expira_em >= ? AND u.ativo = 1",
                (_hash_token(token), _iso(_agora())),
            ).fetchone()
        conexao.close()
        return self._publico(dict(linha)) if linha else None

    def sair(self, token: str) -> None:
        conexao = self._conectar()
        if conexao is None:
            return
        with conexao:
            conexao.execute("DELETE FROM sessoes WHERE token_hash = ?", (_hash_token(token),))
        conexao.close()

    # ---------------------------------------------------------- chaves de API
    def guardar_chave(self, login: str, provedor: str, chave: str) -> str:
        """Cifra e guarda a chave; devolve os quatro últimos caracteres."""
        chave = chave.strip()
        if not chave:
            raise ErroDeConta("A chave está vazia.")
        cifrada = _fernet().encrypt(chave.encode("utf-8")).decode()
        final = chave[-4:]
        with self._trava:
            conexao = self._conectar()
            with conexao:
                conexao.execute(
                    "INSERT INTO chaves (login, provedor, cifrada, final, atualizada_em) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(login, provedor) DO UPDATE SET "
                    "cifrada = excluded.cifrada, final = excluded.final, "
                    "atualizada_em = excluded.atualizada_em",
                    (login, provedor, cifrada, final, _iso(_agora())),
                )
            conexao.close()
        return final

    def chave(self, login: str, provedor: str) -> str | None:
        """A chave em claro, para usar na geração. None se não há.

        Uma chave que não decifra (a mestra mudou) é tratada como ausente: a
        pessoa vê "cadastre a sua chave" em vez de um erro de criptografia.
        """
        conexao = self._conectar()
        if conexao is None:
            return None
        with conexao:
            linha = conexao.execute(
                "SELECT cifrada FROM chaves WHERE login = ? AND provedor = ?", (login, provedor)
            ).fetchone()
        conexao.close()
        if not linha:
            return None
        try:
            from cryptography.fernet import InvalidToken
            return _fernet().decrypt(linha["cifrada"].encode()).decode("utf-8")
        except (CifraIndisponivel, InvalidToken):
            return None

    def chaves_guardadas(self, login: str) -> list[dict]:
        """Quais provedores têm chave, com o final dela. Nunca a chave."""
        conexao = self._conectar()
        if conexao is None:
            return []
        with conexao:
            linhas = conexao.execute(
                "SELECT provedor, final, atualizada_em FROM chaves WHERE login = ? "
                "ORDER BY provedor", (login,)
            ).fetchall()
        conexao.close()
        return [dict(l) for l in linhas]

    def apagar_chave(self, login: str, provedor: str) -> bool:
        conexao = self._conectar()
        if conexao is None:
            return False
        with conexao:
            cursor = conexao.execute(
                "DELETE FROM chaves WHERE login = ? AND provedor = ?", (login, provedor)
            )
        conexao.close()
        return bool(cursor.rowcount)

    # ------------------------------------- contagem (mesma interface de Convites)
    def _campo(self, login: str, campo: str) -> int | None:
        linha = self._linha(login)
        return None if linha is None else linha[campo]

    def limite(self, login: str) -> int:
        return int(self._campo(login, "limite_de_geracoes") or 0)

    def geracoes(self, login: str) -> int:
        return int(self._campo(login, "geracoes") or 0)

    def restantes(self, login: str) -> int | None:
        limite = self.limite(login)
        return max(0, limite - self.geracoes(login)) if limite else None

    def usos(self, login: str) -> int:
        return int(self._campo(login, "usos_da_chave_do_servidor") or 0)

    def cota(self, login: str | None, padrao: int) -> int:
        valor = self._campo(login, "cota_da_chave_do_servidor") if login else None
        return padrao if valor is None else max(0, int(valor))

    def _incrementar(self, login: str, campo: str) -> int:
        with self._trava:
            conexao = self._conectar()
            if conexao is None:
                return 0
            with conexao:
                conexao.execute(
                    f"UPDATE usuarios SET {campo} = {campo} + 1 WHERE login = ?", (login,)
                )
                linha = conexao.execute(
                    f"SELECT {campo} FROM usuarios WHERE login = ?", (login,)
                ).fetchone()
            conexao.close()
        return int(linha[0]) if linha else 0

    def registrar_geracao(self, login: str) -> int:
        return self._incrementar(login, "geracoes")

    def registrar_uso(self, login: str) -> int:
        return self._incrementar(login, "usos_da_chave_do_servidor")
