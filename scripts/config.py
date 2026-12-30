"""Configuração lida do ambiente ou do arquivo .env (nenhuma credencial pode ficar no código)."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def obrigatoria(nome: str) -> str:
    """Valor da variável de ambiente; encerra com uma mensagem clara se ela faltar."""
    valor = (os.getenv(nome) or "").strip()
    if not valor:
        raise SystemExit(f"ERRO: defina {nome} no arquivo .env (modelo em .env.example).")
    return valor
