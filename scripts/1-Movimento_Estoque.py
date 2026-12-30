import argparse
import json
from typing import Any, Dict, List, Optional

from supabase import create_client

from config import obrigatoria
from comum import coletar_paginas, sincronizar

# =======================================================================
# CONFIGURAÇÃO DA API E EMPRESAS
# =======================================================================
URL_BASE = "https://app.omie.com.br/api/v1/estoque/movestoque/"

EMPRESAS = [
    {
        "nome": "Empresa A",
        "app_key": obrigatoria("OMIE_APP_KEY"),
        "app_secret": obrigatoria("OMIE_APP_SECRET"),
    },
]


# =======================================================================
# CONFIGURAÇÃO DO SUPABASE
# =======================================================================
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")
supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)

TABELA_SUPABASE = "movimento_estoque"
# Chave composta para upsert — deve ter UNIQUE CONSTRAINT na tabela do Supabase
ON_CONFLICT = "empresa,codigo_produto,data_movimento"


# =======================================================================
# HELPERS
# =======================================================================
def _to_iso(ddmmyyyy: str) -> str:
    """Converte DD/MM/YYYY para YYYY-MM-DD (ISO 8601)."""
    d, m, y = ddmmyyyy.split("/")
    return f"{y}-{m.zfill(2)}-{d.zfill(2)}"


# =======================================================================
# COLETA E EXPANSÃO
# A API ListarMovimentos retorna TODOS os movimentos históricos (sem filtro
# de data no servidor). O upsert garante idempotência.
# Estrutura: cadastros[].movimentos[] → uma linha por (produto, data).
# =======================================================================
def coletar_movimentos(app_key: str, app_secret: str, codigo_local_estoque: int = 0) -> List[Dict[str, Any]]:
    produtos = coletar_paginas(
        URL_BASE, "ListarMovimentos", app_key, app_secret, "cadastros",
        param={"codigo_local_estoque": codigo_local_estoque}, pausa_s=0.2,
    )
    return _expandir(produtos)


def _expandir(produtos: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Uma linha por (produto, data), somando os movimentos do mesmo dia."""
    # Produto idêntico lido em duas páginas conta uma vez só (senão a soma dobraria).
    unicos = {json.dumps(p, sort_keys=True, default=str): p for p in produtos}.values()

    linhas: Dict[tuple, Dict[str, Any]] = {}
    for produto in unicos:
        cod = str(produto.get("cCodigo", "") or "").strip()
        cod_int = str(produto.get("cCodIntProd", "") or "").strip()
        descricao = str(produto.get("cDescricao", "") or "").strip()
        for mov in (produto.get("movimentos") or []):
            data_raw = str(mov.get("dDataMovimento", "") or "").strip()
            if not data_raw:
                continue
            data_iso = _to_iso(data_raw)
            linha = linhas.setdefault((cod, data_iso), {
                "codigo_produto": cod,
                "codigo_integracao": cod_int,
                "descricao": descricao,
                "data_movimento": data_iso,
                "qtde_entradas": 0.0,
                "qtde_saidas": 0.0,
            })
            linha["qtde_entradas"] = round(linha["qtde_entradas"] + float(mov.get("nQtdeEntradas", 0) or 0), 6)
            linha["qtde_saidas"] = round(linha["qtde_saidas"] + float(mov.get("nQtdeSaidas", 0) or 0), 6)
    return list(linhas.values())


# =======================================================================
# EXECUÇÃO PRINCIPAL
# =======================================================================
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Coleta Movimentos de Estoque → Supabase")
    parser.add_argument("--codigo-local", type=int, default=0)
    # A API devolve sempre o histórico completo, então a tabela é sincronizada por inteiro.
    # As datas são aceitas só porque o run_all.py as envia.
    parser.add_argument("--start-date", default=None, help="Ignorado.")
    parser.add_argument("--end-date", default=None, help="Ignorado.")
    args = parser.parse_args(argv)

    for empresa in EMPRESAS:
        print(f"--- Extraindo filial: {empresa['nome']} ---")
        linhas = coletar_movimentos(empresa["app_key"], empresa["app_secret"], args.codigo_local)
        for linha in linhas:
            linha["empresa"] = empresa["nome"]
        sincronizar(supabase_client, TABELA_SUPABASE, linhas, ON_CONFLICT, escopo={"empresa": empresa["nome"]},
                    manter_vazio=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
