import sys
import time
from typing import Any, Dict, List

from supabase import create_client

from config import obrigatoria
from comum import ColetaIncompleta, coletar_paginas, post_omie, sincronizar

# =======================================================================
# CONFIGURAÇÃO
# =======================================================================
URL_BASE = "https://app.omie.com.br/api/v1/produtos/recebimentonfe/"
APP_KEY = obrigatoria("OMIE_APP_KEY")
APP_SECRET = obrigatoria("OMIE_APP_SECRET")

# =======================================================================
# CREDENCIAIS SUPABASE
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")

supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)
# =======================================================================

# Tabela onde os itens serão salvos
TABELA_SUPABASE = "itens_recebimentos_nfe"
# Chave primária sintética gerada em Python: "{nidreceb}_{niditem}"
ID_CAMPO = "item_id"

# =======================================================================
# CHAMADA À API
# =======================================================================
def listar_ids_recebimentos() -> List[int]:
    """Busca todos os nIdReceb disponíveis na API OMIE via ListarRecebimentos."""
    recebimentos = coletar_paginas(
        URL_BASE, "ListarRecebimentos", APP_KEY, APP_SECRET, "recebimentos",
        campo_pagina="nPagina", campo_tamanho="nRegistrosPorPagina",
    )
    ids = [(r.get("cabec") or r.get("cabecalho") or {}).get("nIdReceb") or r.get("nIdReceb") for r in recebimentos]
    return list(dict.fromkeys(int(i) for i in ids if i))


def consultar_recebimento(id_receb: int) -> Dict[str, Any]:
    data = post_omie(URL_BASE, {
        "call": "ConsultarRecebimento",
        "app_key": APP_KEY,
        "app_secret": APP_SECRET,
        "param": [{"nIdReceb": id_receb}],
    }, timeout=30, max_retries=3)
    if data is None:
        raise ColetaIncompleta(f"NF {id_receb} listada, mas não encontrada na consulta")
    return data


def itens_da_nota(id_receb: int, detalhe: Dict[str, Any]) -> List[Dict[str, Any]]:
    linhas: List[Dict[str, Any]] = []
    for posicao, item in enumerate(detalhe.get("itensRecebimento") or [], 1):
        prod = item.get("itensCabec") or {}
        niditem = prod.get("nIdItem")
        linhas.append({
            # chave primária sintética; sem nIdItem, usa a posição do item na nota
            ID_CAMPO: f"{id_receb}_{niditem or f'pos{posicao}'}",
            "nidreceb": id_receb,
            "niditem": niditem,
            "codigo_produto_omie": prod.get("nIdProduto"),
            "codigo_sku": prod.get("cCodigoProduto"),
            "descricao_produto": prod.get("cDescricaoProduto"),
            "cfop": prod.get("cCFOP"),
            "quantidade": prod.get("nQtdeNFe"),
            "valor_unitario": prod.get("nPrecoUnit"),
            "valor_total_item": prod.get("vTotalItem"),
        })
    return linhas


# =======================================================================
# EXECUÇÃO PRINCIPAL
# =======================================================================
def main() -> int:
    print("EXTRAÇÃO DE ITENS DOS RECEBIMENTOS - OMIE")
    ids_notas = listar_ids_recebimentos()
    print(f"Total de notas a consultar: {len(ids_notas)}")

    itens: List[Dict[str, Any]] = []
    falhas: set = set()
    seguidas = 0
    for i, id_receb in enumerate(ids_notas, 1):
        try:
            itens.extend(itens_da_nota(id_receb, consultar_recebimento(id_receb)))
            seguidas = 0
        except ColetaIncompleta as e:
            print(f"ERRO na NF {id_receb}: {e}", file=sys.stderr)
            falhas.add(str(id_receb))
            seguidas += 1
            if seguidas >= 5:
                raise ColetaIncompleta("5 notas seguidas com erro; nada foi gravado.") from e
        if i % 50 == 0:
            print(f"  {i}/{len(ids_notas)} notas consultadas")
        time.sleep(0.3)

    # As notas que falharam mantêm no banco os itens que já tinham.
    sincronizar(supabase_client, TABELA_SUPABASE, itens, ID_CAMPO,
                preservar=lambda linha: linha[ID_CAMPO].split("_")[0] in falhas)
    if falhas:
        print(f"{len(falhas)} notas não puderam ser consultadas.", file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
