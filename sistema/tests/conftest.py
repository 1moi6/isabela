"""Isolamento comum a toda a suíte.

As contas vivem em `usuarios.db`, ao lado do banco. Na máquina que serve o
sistema esse arquivo existe, e a existência dele liga o modo compartilhado:
sem este isolamento, os testes do modo local passariam aqui e falhariam lá.
"""

import pytest

from api import main as api_main
from questoes.usuarios import Usuarios


@pytest.fixture(autouse=True)
def _contas_isoladas(tmp_path, monkeypatch):
    monkeypatch.setattr(api_main, "_usuarios", Usuarios(tmp_path / "usuarios.db"))
    monkeypatch.delenv("QUESTOES_CHAVE_CIFRA", raising=False)
