from typing import Any, Dict, List, Optional

import pandas as pd
from supabase import create_client

from config import obrigatoria
from comum import coletar_paginas, sincronizar

# =======================================================================
# CONFIGURAÇÃO DOS PARÂMETROS DA API
# =======================================================================
URL_BASE = "https://app.omie.com.br/api/v1/produtos/nfconsultar/"
APP_KEY = obrigatoria("OMIE_APP_KEY")
APP_SECRET = obrigatoria("OMIE_APP_SECRET")

# Classificação da operação (Pedido de Venda / Devolução ao Fornecedor /
# Devolução Emissão do Cliente — as mesmas 3 categorias do filtro "Operação"
# do Omie). NÃO usa o parâmetro de request "opPedido" (não confiável — uma
# consulta simples por data já mostrou trazer os 3 tipos, mas o filtro
# opPedido=11/21/23/13 excluía a "Devolução (Emissão do Cliente)").
# A classificação usa campos padrão e sempre presentes da NFe: finNFe
# (finalidade: 1=Normal, 4=Devolução) e tpNF (0=Entrada, 1=Saída).
OP_PEDIDO_DESCRICOES: Dict[str, str] = {
    "11": "Pedido de Venda",
    "23": "Devolução ao Fornecedor",
    "13": "Devolução (Emissão do Cliente)",
}


def _classificar_operacao(nota: Dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """Classifica a nota em uma das 3 operações do relatório usando finNFe+tpNF.

    Retorna (codigo, descricao) ou (None, None) se a nota nao pertence a
    nenhuma das 3 categorias (ex: compra, nota complementar, ajuste) — nesse
    caso a nota fica de fora do relatorio de vendas.
    """
    ide = nota.get("ide", {}) or {}
    fin_nfe = str(ide.get("finNFe") or "").strip()
    tp_nf = str(ide.get("tpNF") or "").strip()

    if fin_nfe == "1" and tp_nf == "1":
        return "11", OP_PEDIDO_DESCRICOES["11"]
    if fin_nfe == "4" and tp_nf == "1":
        return "23", OP_PEDIDO_DESCRICOES["23"]
    if fin_nfe == "4" and tp_nf == "0":
        return "13", OP_PEDIDO_DESCRICOES["13"]
    return None, None

# =======================================================================
# CONFIGURAÇÃO DO SUPABASE
# =======================================================================
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")
TABELA = "vendas"
ID_CAMPO = "venda_id"

supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)


def coletar_notas() -> List[Dict[str, Any]]:
    """Busca todas as notas fiscais (histórico completo)."""
    return coletar_paginas(
        URL_BASE, "ListarNF", APP_KEY, APP_SECRET, "nfCadastro",
        param={"apenas_importado_api": "N", "ordenar_por": "CODIGO"},
        tamanho=100, param_em_lista=False,
    )


def coletar_e_classificar_notas() -> List[Dict[str, Any]]:
    """
    Faz UMA única varredura (sem filtro de opPedido — nao confiavel) e
    classifica cada nota via finNFe+tpNF. Notas fora das 3 categorias do
    relatorio (compra, complementar, ajuste etc.) sao descartadas aqui.
    """
    todas_notas = coletar_notas()
    print(f"[classificacao] {len(todas_notas)} notas brutas recebidas da API.")

    notas_classificadas: List[Dict[str, Any]] = []
    descartadas = 0
    for nota in todas_notas:
        codigo, _desc = _classificar_operacao(nota)
        if codigo is None:
            descartadas += 1
            continue
        nota["_opPedido_filtro"] = codigo
        notas_classificadas.append(nota)

    print(
        f"[classificacao] {len(notas_classificadas)} notas dentro do relatorio "
        f"(Pedido de Venda / Devolução ao Fornecedor / Devolução Emissão do Cliente), "
        f"{descartadas} descartadas (fora dessas 3 categorias)."
    )
    return notas_classificadas


# =======================================================================
# FUNÇÃO PARA EXPANDIR DADOS ANINHADOS
# =======================================================================
def _fmt_date(value) -> str | None:
    """Converte data DD/MM/YYYY → YYYY-MM-DD (ISO). Retorna None se vazio/inválido."""
    if not value:
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        d, m, y = s.split("/")
        return f"{y}-{m.zfill(2)}-{d.zfill(2)}"
    except Exception:
        return s


def expandir_notas_fiscais(notas: List[Dict]) -> pd.DataFrame:
    """
    Expande todos os níveis de dados aninhados das notas fiscais.
    Equivalente às operações de ExpandRecordColumn e ExpandListColumn do Power Query.
    Args:
        notas: Lista de notas fiscais com dados aninhados
    Returns:
        DataFrame com todos os dados expandidos
    """
    registros_expandidos = []

    for nota in notas:
        # Extrai dados principais
        ide = nota.get("ide", {})
        compl = nota.get("compl", {})
        nf_dest_int = nota.get("nfDestInt", {})
        det_list = nota.get("det", [])
        total = nota.get("total", {})
        titulos_list = nota.get("titulos", [])
        pedido = nota.get("pedido", {})

        # Extrai dados de total
        icms_tot = total.get("ICMSTot", {})
        issqn_tot = total.get("ISSQNtot", {})
        ret_trib = total.get("retTrib", {})

        # Se não houver itens (det), cria um registro vazio
        if not det_list:
            det_list = [{}]

        # Se não houver títulos, cria um registro vazio
        if not titulos_list:
            titulos_list = [{}]

        # Itera sobre cada combinação de det e titulos
        for det_item in det_list:
            nf_prod_int = det_item.get("nfProdInt", {})
            prod = det_item.get("prod", {})
            rastreabilidade = det_item.get("rastreabilidade", {})

            # CFOP 1.202 = devolução de venda (emissão do cliente): o custo
            # (CMC) tem que entrar negativo no relatório, pois é mercadoria
            # voltando pro estoque, revertendo o custo da venda original.
            cmc_total = prod.get("nCMCTotal")
            cmc_unitario = prod.get("nCMCUnitario")
            if prod.get("CFOP") == "1.202":
                if isinstance(cmc_total, (int, float)):
                    cmc_total = -abs(cmc_total)
                if isinstance(cmc_unitario, (int, float)):
                    cmc_unitario = -abs(cmc_unitario)

            for titulo in titulos_list:
                # Monta o registro expandido completo
                registro = {
                    # Chave sintética: nIdNF_nCodItem_nCodTitulo_nParcela
                    "venda_id": f"{compl.get('nIdNF')}_{nf_prod_int.get('nCodItem')}_{titulo.get('nCodTitulo')}_{titulo.get('nParcela')}",

                    # Dados de ide
                    "cDeneg": ide.get("cDeneg"),
                    "dCan": _fmt_date(ide.get("dCan")),
                    "dEmi": _fmt_date(ide.get("dEmi")),
                    "dInut": _fmt_date(ide.get("dInut")),
                    "dReg.1": _fmt_date(ide.get("dReg")),
                    "dSaiEnt": _fmt_date(ide.get("dSaiEnt")),
                    "finNFe": ide.get("finNFe"),
                    "hEmi": ide.get("hEmi"),
                    "hSaiEnt": ide.get("hSaiEnt"),
                    "indPag": ide.get("indPag"),
                    "mod": ide.get("mod"),
                    "nNF": ide.get("nNF"),
                    "serie": ide.get("serie"),
                    "tpAmb": ide.get("tpAmb"),
                    "tpNF": ide.get("tpNF"),

                    # Dados de compl
                    "cChaveNFe": compl.get("cChaveNFe"),
                    "cCodCateg.1": compl.get("cCodCateg"),
                    "cModFrete": compl.get("cModFrete"),
                    "nIdNF": compl.get("nIdNF"),
                    "nIdPedido": compl.get("nIdPedido"),
                    "nIdReceb": compl.get("nIdReceb"),
                    "nIdTransp": compl.get("nIdTransp"),

                    # Dados de nfDestInt
                    "cCodCliInt": nf_dest_int.get("cCodCliInt"),
                    "cRazao": nf_dest_int.get("cRazao"),
                    "cnpj_cpf": nf_dest_int.get("cnpj_cpf"),
                    "nCodCli": nf_dest_int.get("nCodCli"),

                    # Dados de titulos
                    "cCodCateg": titulo.get("cCodCateg"),
                    "cCodIntTitulo": titulo.get("cCodIntTitulo"),
                    "cDoc": titulo.get("cDoc"),
                    "cNumTitulo": titulo.get("cNumTitulo"),
                    "cPagForma": titulo.get("cPagForma"),
                    "dDtEmissao": _fmt_date(titulo.get("dDtEmissao")),
                    "dDtPrevisao": _fmt_date(titulo.get("dDtPrevisao")),
                    "dDtVenc": _fmt_date(titulo.get("dDtVenc")),
                    "dReg": _fmt_date(titulo.get("dReg")),
                    "nCodComprador": titulo.get("nCodComprador"),
                    "nCodProjeto": titulo.get("nCodProjeto"),
                    "nCodTitRepet": titulo.get("nCodTitRepet"),
                    "nCodTitulo": titulo.get("nCodTitulo"),
                    "nCodVendedor": titulo.get("nCodVendedor"),
                    "nParcela": titulo.get("nParcela"),
                    "nTotParc": titulo.get("nTotParc"),
                    "nValorTitulo": titulo.get("nValorTitulo"),

                    # Dados de nfProdInt
                    "cCodItemInt": nf_prod_int.get("cCodItemInt"),
                    "cCodProdInt": nf_prod_int.get("cCodProdInt"),
                    "nCodItem": nf_prod_int.get("nCodItem"),
                    "nCodProd": nf_prod_int.get("nCodProd"),

                    # Dados de prod
                    "CFOP": prod.get("CFOP"),
                    "EXTIPI": prod.get("EXTIPI"),
                    "NCM": prod.get("NCM"),
                    "cCOFINSRetido": prod.get("cCOFINSRetido"),
                    "cCSLLRetido": prod.get("cCSLLRetido"),
                    "cEAN": prod.get("cEAN"),
                    "cEANTrib": prod.get("cEANTrib"),
                    "cINSSRetido": prod.get("cINSSRetido"),
                    "cIRRetido": prod.get("cIRRetido"),
                    "cISSRetido": prod.get("cISSRetido"),
                    "cOrigem": prod.get("cOrigem"),
                    "cPISRetido": prod.get("cPISRetido"),
                    "cProd": prod.get("cProd"),
                    "cProdOrig": prod.get("cProdOrig"),
                    "codigo_local_estoque": prod.get("codigo_local_estoque"),
                    "indTot": prod.get("indTot"),
                    "nCMCTotal": cmc_total,
                    "nCMCUnitario": cmc_unitario,
                    "pCOFINS": prod.get("pCOFINS"),
                    "pICMS": prod.get("pICMS"),
                    "pIcmsInterest": prod.get("pIcmsInterest"),
                    "pIcmsUfDest": prod.get("pIcmsUfDest"),
                    "pMVAST": prod.get("pMVAST"),
                    "pPIS": prod.get("pPIS"),
                    "pRedBC": prod.get("pRedBC"),
                    "pRedBcICMDest": prod.get("pRedBcICMDest"),
                    "qCom": prod.get("qCom"),
                    "qTrib": prod.get("qTrib"),
                    "uCom": prod.get("uCom"),
                    "uTrib": prod.get("uTrib"),
                    "vBC": prod.get("vBC"),
                    "vBCCOFINS": prod.get("vBCCOFINS"),
                    "vBCIPI": prod.get("vBCIPI"),
                    "vBCISS": prod.get("vBCISS"),
                    "vBCPIS": prod.get("vBCPIS"),
                    "vBCST": prod.get("vBCST"),
                    "vBCUFDest": prod.get("vBCUFDest"),
                    "vCOFINS": prod.get("vCOFINS"),
                    "vDesc": prod.get("vDesc"),
                    "vFrete": prod.get("vFrete"),
                    "vICMDest": prod.get("vICMDest"),
                    "vICMRemet": prod.get("vICMRemet"),
                    "vICMS": prod.get("vICMS"),
                    "vOutro": prod.get("vOutro"),
                    "vPIS": prod.get("vPIS"),
                    "vProd": prod.get("vProd"),
                    "vSeg": prod.get("vSeg"),
                    "vTotItem": prod.get("vTotItem"),
                    "vUnCom": prod.get("vUnCom"),
                    "vUnTrib": prod.get("vUnTrib"),
                    "xProd": prod.get("xProd"),
                    "xProdOrig": prod.get("xProdOrig"),

                    # Dados de ICMSTot
                    "vBC.1": icms_tot.get("vBC"),
                    "vBCST.1": icms_tot.get("vBCST"),
                    "vCOFINS.1": icms_tot.get("vCOFINS"),
                    "vDesc.1": icms_tot.get("vDesc"),
                    "vFrete.1": icms_tot.get("vFrete"),
                    "vICMS.1": icms_tot.get("vICMS"),
                    "vICMSDesonerado": icms_tot.get("vICMSDesonerado"),
                    "vII": icms_tot.get("vII"),
                    "vIPI": icms_tot.get("vIPI"),
                    "vNF": icms_tot.get("vNF"),
                    "vOutro.1": icms_tot.get("vOutro"),
                    "vPIS.1": icms_tot.get("vPIS"),
                    "vProd.1": icms_tot.get("vProd"),
                    "vST": icms_tot.get("vST"),
                    "vSeg.1": icms_tot.get("vSeg"),
                    "vTotTrib": icms_tot.get("vTotTrib"),

                    # Dados de ISSQNtot
                    "vBC.2": issqn_tot.get("vBC"),
                    "vCOFINS.2": issqn_tot.get("vCOFINS"),
                    "vISS": issqn_tot.get("vISS"),
                    "vPIS.2": issqn_tot.get("vPIS"),
                    "vServ": issqn_tot.get("vServ"),

                    # Dados de retTrib
                    "vBCIRRF": ret_trib.get("vBCIRRF"),
                    "vBCRetPrev": ret_trib.get("vBCRetPrev"),
                    "vIRRF": ret_trib.get("vIRRF"),
                    "vRetCOFINS": ret_trib.get("vRetCOFINS"),
                    "vRetCSLL": ret_trib.get("vRetCSLL"),
                    "vRetPIS": ret_trib.get("vRetPIS"),
                    "vRetPrev ": ret_trib.get("vRetPrev "),

                    # Código de operação de pedido usado no filtro da API e sua
                    # descrição (11=Venda de Produto, 21=Compra de Produto,
                    # 23=Devolução ao Fornecedor, 13=Devoluções).
                    # Vira "oppedido2"/"descoppedido" no Supabase (colunas sempre em minusculo).
                    "opPedido2": nota.get("_opPedido_filtro"),
                    "DescOpPedido": OP_PEDIDO_DESCRICOES.get(nota.get("_opPedido_filtro"), ""),
                }

                registros_expandidos.append(registro)

    # Converte para DataFrame
    df = pd.DataFrame(registros_expandidos)

    # Converte campos de código/ID para texto
    _cols_codigo = [
        "nIdNF", "nIdPedido", "nIdReceb", "nIdTransp", "nCodCli",
        "nCodComprador", "nCodProjeto", "nCodTitRepet", "nCodTitulo",
        "nCodVendedor", "nParcela", "nTotParc", "nCodItem", "nCodProd", "nNF",
    ]
    for col in _cols_codigo:
        if col in df.columns:
            df[col] = df[col].apply(
                lambda v: str(int(v)) if isinstance(v, (int, float)) and pd.notna(v) else (str(v) if v is not None else None)
            )

    return df


# =======================================================================
# LÓGICA PRINCIPAL
# =======================================================================
def main() -> int:
    """Busca o histórico completo e deixa a tabela igual à Omie."""
    print("Iniciando busca de Notas Fiscais na API OMIE...")
    notas = coletar_e_classificar_notas()
    df = expandir_notas_fiscais(notas)
    print(f"{len(notas)} notas fiscais, {len(df)} linhas.")
    sincronizar(supabase_client, TABELA, df, ID_CAMPO, tentativas_coluna=3)
    return 0


# =======================================================================
# EXECUÇÃO
# =======================================================================
if __name__ == "__main__":
    raise SystemExit(main())
