"""Funções comuns dos scripts de coleta (Omie → Supabase).

Regras que garantem a idempotência:
  1. A coleta é "tudo ou nada": erro ou página faltando gera exceção, nunca lista parcial.
  2. A tabela nunca é apagada antes de gravar. A gravação é por chave (upsert) e só
     depois são removidos os registros que não existem mais na origem.
  3. Se a remoção for grande demais (padrão: mais de 50% da tabela), nada é removido e o
     script termina com erro. Para autorizar um caso legítimo, defina SYNC_MAX_REMOCAO_PCT=100.

Rodar de novo com os mesmos dados de origem deixa a tabela exatamente igual.
O nome do arquivo não casa com "[12]-*.py", portanto o run_all.py não o executa.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import httpx
import pandas as pd
import requests
from postgrest.exceptions import APIError

LOTE_GRAVACAO = 500
LOTE_REMOCAO = 100
LOTE_LEITURA = 1000
MIN_LINHAS_TRAVA = 20
TENTATIVAS_BANCO = 4

Registro = Dict[str, Any]


class ColetaIncompleta(RuntimeError):
    """A origem não devolveu todos os dados; nada deve ser removido do banco."""


# =======================================================================
# OMIE
# =======================================================================
def _sem_registros(data: Registro) -> bool:
    """A Omie responde com este erro quando a consulta/página não tem registros."""
    texto = str(data.get("faultstring") or data.get("faultString") or "")
    codigo = str(data.get("faultcode") or data.get("faultCode") or "")
    return bool(re.search(r"n[ãa]o existem registros", texto, re.I)) or codigo.endswith("-5113")


def post_omie(url: str, payload: Registro, timeout: int = 120, max_retries: int = 5) -> Optional[Registro]:
    """Chama a Omie. Retorna None só quando ela informa que não há registros."""
    ultimo_erro: Any = None
    for tentativa in range(1, max_retries + 1):
        espera = min(2 ** tentativa, 30)
        try:
            resp = requests.post(url, json=payload, headers={"Content-Type": "application/json"}, timeout=timeout)
            try:
                data = resp.json()
            except ValueError:
                data = None

            if isinstance(data, dict):
                if _sem_registros(data):
                    return None
                erro = data.get("faultstring") or data.get("faultString") or data.get("omie_fail")
                if erro:
                    m = re.search(r"(\d+)\s*segundo", str(erro))
                    if m:
                        espera = min(int(m.group(1)) + 1, 90)
                    raise RuntimeError(f"HTTP {resp.status_code}: {erro}")
            resp.raise_for_status()
            if not isinstance(data, dict):
                raise RuntimeError("resposta da Omie não é um objeto JSON")
            return data
        except Exception as e:
            ultimo_erro = e
            # Chave bloqueada por excesso de uso (~30 min): insistir só prolonga o bloqueio.
            if "HTTP 425" in str(e) or "bloqueada" in str(e).lower() or tentativa == max_retries:
                break
            time.sleep(espera)
    raise ColetaIncompleta(f"Falha na Omie ({payload.get('call')}): {ultimo_erro}")


def _primeiro_int(data: Registro, campos: Iterable[str]) -> int:
    for campo in campos:
        try:
            return int(data[campo])
        except (KeyError, TypeError, ValueError):
            continue
    return 0


def coletar_paginas(
    url: str,
    call: str,
    app_key: str,
    app_secret: str,
    lista: Union[str, Sequence[str]],
    *,
    param: Optional[Registro] = None,
    campo_pagina: str = "pagina",
    campo_tamanho: str = "registros_por_pagina",
    tamanho: int = 500,
    param_em_lista: bool = True,
    pausa_s: float = 0.0,
    silencioso: bool = False,
    conferir_total: bool = True,
) -> List[Registro]:
    """Busca todas as páginas. Levanta ColetaIncompleta se faltar alguma."""
    if not app_key or not app_secret:
        raise RuntimeError("Credenciais da Omie não configuradas.")
    nomes_lista = [lista] if isinstance(lista, str) else list(lista)
    todos: List[Registro] = []
    pagina, total_paginas, total_registros = 1, 0, 0

    while True:
        corpo = {**(param or {}), campo_pagina: pagina, campo_tamanho: tamanho}
        data = post_omie(url, {
            "call": call,
            "app_key": app_key,
            "app_secret": app_secret,
            "param": [corpo] if param_em_lista else corpo,
        })
        itens: List[Registro] = []
        if data is not None:
            itens = next((data[n] for n in nomes_lista if data.get(n)), [])
            total_paginas = _primeiro_int(data, ("total_de_paginas", "nTotPaginas", "nTotalPaginas"))
            total_registros = _primeiro_int(data, ("total_de_registros", "nTotRegistros", "nTotalRegistros"))

        if not itens:
            # Só é normal vir vazio na 1ª página (sem dados) ou no fim da paginação.
            if pagina < total_paginas:
                raise ColetaIncompleta(f"{call}: página {pagina}/{total_paginas} veio vazia.")
            break

        todos.extend(itens)
        if not silencioso:
            print(f"  {call}: página {pagina}/{total_paginas or '?'} - {len(itens)} registros")
        if total_paginas and pagina >= total_paginas:
            break
        pagina += 1
        if pausa_s > 0:
            time.sleep(pausa_s)

    # conferir_total=False: serviços cujo total pode contar itens que a lista omite.
    if conferir_total and len(todos) < total_registros:
        raise ColetaIncompleta(f"{call}: vieram {len(todos)} de {total_registros} registros.")
    return todos


# =======================================================================
# PREPARAÇÃO DOS DADOS
# =======================================================================
def limpar_valor(v: Any) -> Any:
    """Converte para tipos aceitos pelo Supabase ('' / NaN / inf → None; 10.0 → 10)."""
    if v is None or v is pd.NA or v is pd.NaT:
        return None
    if hasattr(v, "item") and not isinstance(v, (list, dict, str)):
        v = v.item()  # tipos do numpy
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return int(v) if v == int(v) else v
    if isinstance(v, str):
        return v if v != "" else None
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def _para_registros(dados: Union[pd.DataFrame, List[Registro]], chaves: Sequence[str],
                    manter_vazio: bool = False) -> List[Registro]:
    linhas = dados.to_dict(orient="records") if isinstance(dados, pd.DataFrame) else dados
    registros = []
    for linha in linhas:
        linha = {str(k).lower(): v for k, v in linha.items()}
        # Na chave, texto vazio continua vazio: nulo não é barrado pelo UNIQUE e duplicaria.
        registros.append({k: "" if (manter_vazio or k in chaves) and isinstance(v, str) and not v else limpar_valor(v)
                          for k, v in linha.items()})
    return registros


def _conteudo(linha: Registro) -> str:
    return json.dumps(linha, sort_keys=True, ensure_ascii=False, default=str)


def garantir_ids_unicos(linhas: List[Registro], campo_id: str, campo_detalhe: str) -> List[Registro]:
    """Dá um ID próprio e estável a cada linha quando o ID base se repete.
    - ID que já é único: não muda (compatível com o que está no banco).
    - ID repetido (ex.: título rateado em 2 categorias): vira "<id>|<detalhe>".
    - Se ainda repetir, recebe um número de ordem definido pelo conteúdo, de modo que
      não depende da ordem em que a API devolveu as linhas.
    Linhas 100% iguais (mesmo registro lido em duas páginas) são descartadas.
    """
    unicas = list({_conteudo({k: limpar_valor(v) for k, v in l.items()}): l for l in linhas}.items())

    por_id: Dict[str, List[Tuple[str, Registro]]] = {}
    for conteudo, linha in unicas:
        por_id.setdefault(str(linha[campo_id]), []).append((conteudo, linha))

    saida: List[Registro] = []
    for base, grupo in por_id.items():
        if len(grupo) == 1:
            saida.append(grupo[0][1])
            continue
        contagem: Dict[str, int] = {}
        for _, linha in sorted(grupo, key=lambda g: g[0]):
            novo = f"{base}|{linha.get(campo_detalhe) or ''}"
            contagem[novo] = contagem.get(novo, 0) + 1
            if contagem[novo] > 1:
                novo = f"{novo}|{contagem[novo]}"
            saida.append({**linha, campo_id: novo})
    return saida


# =======================================================================
# SUPABASE
# =======================================================================
def _executar(consulta: Any) -> Any:
    """Executa com novas tentativas em falha de rede (toda operação aqui é repetível)."""
    for tentativa in range(1, TENTATIVAS_BANCO + 1):
        try:
            return consulta.execute()
        except httpx.TransportError:
            if tentativa == TENTATIVAS_BANCO:
                raise
            time.sleep(2 ** tentativa)


def _chave_texto(valor: Any) -> str:
    texto = str(limpar_valor(valor))
    return re.sub(r"^(\d{4}-\d{2}-\d{2})T00:00:00(\.0+)?(Z|\+00:00)?$", r"\1", texto)


def ler_tudo(client: Any, tabela: str, colunas: str, ordem: Sequence[str],
             escopo: Optional[Registro] = None) -> List[Registro]:
    """Lê todas as linhas, em ordem fixa (sem ordem, a paginação pode pular/repetir)."""
    linhas: List[Registro] = []
    while True:
        consulta = client.table(tabela).select(colunas)
        for col, val in (escopo or {}).items():
            consulta = consulta.eq(col, val)
        for col in ordem:
            consulta = consulta.order(col)
        lote = _executar(consulta.range(len(linhas), len(linhas) + LOTE_LEITURA - 1)).data or []
        if not lote:
            return linhas
        linhas.extend(lote)


def _gravar(client: Any, tabela: str, registros: List[Registro], chaves: List[str], tentativas_coluna: int) -> None:
    ignoradas: set = set()
    tentativas: Dict[str, int] = {}
    for i in range(0, len(registros), LOTE_GRAVACAO):
        while True:
            lote = [{k: v for k, v in r.items() if k not in ignoradas} for r in registros[i:i + LOTE_GRAVACAO]]
            try:
                _executar(client.table(tabela).upsert(lote, on_conflict=",".join(chaves)))
                break
            except APIError as e:
                msg = str(e)
                m = (re.search(r"Could not find the '([^']+)' column", msg)
                     or re.search(r'column "([^"]+)" does not exist', msg))
                if not m or m.group(1) in chaves or m.group(1) in ignoradas:
                    raise
                coluna = m.group(1)
                tentativas[coluna] = tentativas.get(coluna, 0) + 1
                if tentativas[coluna] <= tentativas_coluna:
                    time.sleep(3 * tentativas[coluna])  # cache de schema após ALTER TABLE
                    continue
                print(f"  [AVISO] Coluna '{coluna}' não existe em '{tabela}' e foi ignorada.")
                ignoradas.add(coluna)


def _remover(client: Any, tabela: str, chaves: List[str], ausentes: List[Registro],
             escopo: Optional[Registro]) -> None:
    # Agrupa pelas colunas que menos variam para fazer poucos DELETEs.
    principal = max(chaves, key=lambda c: len({_chave_texto(a[c]) for a in ausentes}))
    outras = [c for c in chaves if c != principal]
    grupos: Dict[tuple, List[Any]] = {}
    for a in ausentes:
        grupos.setdefault(tuple(a[c] for c in outras), []).append(a[principal])
    for fixos, valores in grupos.items():
        cheios = [v for v in valores if v != ""]
        lotes = [cheios[i:i + LOTE_REMOCAO] for i in range(0, len(cheios), LOTE_REMOCAO)]
        if len(cheios) < len(valores):
            lotes.append([""])  # in.() não casa texto vazio; precisa de eq
        for lote in lotes:
            consulta = client.table(tabela).delete()
            consulta = consulta.eq(principal, "") if lote == [""] else consulta.in_(principal, lote)
            for col, val in {**(escopo or {}), **dict(zip(outras, fixos))}.items():
                consulta = consulta.eq(col, val)
            _executar(consulta)


def sincronizar(
    client: Any,
    tabela: str,
    dados: Union[pd.DataFrame, List[Registro]],
    chave: str,
    *,
    remover_ausentes: bool = True,
    escopo: Optional[Registro] = None,
    preservar: Optional[Callable[[Registro], bool]] = None,
    tentativas_coluna: int = 0,
    manter_vazio: bool = False,
) -> int:
    """Deixa a tabela (ou o recorte `escopo`) igual a `dados`, sem apagar antes de gravar.
    chave: coluna(s) do UNIQUE/PK, separadas por vírgula.
    remover_ausentes=False: só insere/atualiza (coleta parcial, por período).
    preservar: linhas do banco para as quais retorna True nunca são removidas.
    manter_vazio=True: grava texto vazio como "" em vez de nulo.
    """
    chaves = [c.strip() for c in chave.split(",")]
    registros = _para_registros(dados, chaves, manter_vazio)

    por_chave: Dict[tuple, Registro] = {}
    conflitos = 0
    for r in registros:
        if any(r.get(c) is None for c in chaves):
            raise RuntimeError(f"'{tabela}': registro sem valor na chave ({chave}); nada foi gravado.")
        k = tuple(_chave_texto(r[c]) for c in chaves)
        if k in por_chave and _conteudo(por_chave[k]) != _conteudo(r):
            conflitos += 1
        por_chave[k] = r
    if conflitos:
        print(f"  [AVISO] {conflitos} registros com a mesma chave e conteúdo diferente; mantido o último.")
    registros = list(por_chave.values())

    if registros:
        _gravar(client, tabela, registros, chaves, tentativas_coluna)
    if not remover_ausentes:
        print(f"[OK] '{tabela}': {len(registros)} registros gravados.")
        return len(registros)

    no_banco = {tuple(_chave_texto(l[c]) for c in chaves): l
                for l in ler_tudo(client, tabela, ",".join(chaves), chaves, escopo)}
    if any(k not in no_banco for k in por_chave):
        raise RuntimeError(f"'{tabela}': há registros gravados que não foram relidos; nada foi removido.")

    ausentes = [l for k, l in no_banco.items() if k not in por_chave and not (preservar and preservar(l))]
    if ausentes:
        limite = float(os.getenv("SYNC_MAX_REMOCAO_PCT") or 50)
        pct = 100 * len(ausentes) / len(no_banco)
        if limite < 100 and (not registros or (len(no_banco) >= MIN_LINHAS_TRAVA and pct > limite)):
            raise RuntimeError(
                f"'{tabela}': {len(ausentes)} de {len(no_banco)} registros ({pct:.0f}%) seriam removidos. "
                "Nada foi removido. Confira a origem; se estiver certo, rode com SYNC_MAX_REMOCAO_PCT=100."
            )
        _remover(client, tabela, chaves, ausentes, escopo)
    print(f"[OK] '{tabela}': {len(registros)} registros gravados, {len(ausentes)} removidos.")
    return len(registros)


def datas_sem_dados(client: Any, tabela: str, coluna: str, datas: Iterable[Any],
                    escopo: Optional[Registro] = None) -> List[Any]:
    """Datas que ainda não têm nenhuma linha na tabela (lacunas a preencher)."""
    faltando = []
    for d in datas:
        consulta = client.table(tabela).select(coluna).eq(coluna, str(d))
        for col, val in (escopo or {}).items():
            consulta = consulta.eq(col, val)
        if not _executar(consulta.limit(1)).data:
            faltando.append(d)
    return faltando


def processar_por_data(datas: Sequence[Any], processar: Callable[[Any], None]) -> int:
    """Processa cada data isoladamente; a falha de uma não perde as demais.

    Retorna 0 se todas deram certo e 1 se alguma falhou (o run_all.py mostra o erro).
    """
    import sys

    falhas, seguidas = [], 0
    for i, d in enumerate(datas, 1):
        print(f"[{i}/{len(datas)}] {d}")
        try:
            processar(d)
            seguidas = 0
        except Exception as e:
            falhas.append(d)
            seguidas += 1
            print(f"ERRO em {d}: {e}", file=sys.stderr)
            if seguidas >= 3:
                print("3 datas seguidas com erro; execução interrompida.", file=sys.stderr)
                break
    if falhas:
        print(f"Datas com erro: {', '.join(map(str, falhas))}", file=sys.stderr)
        return 1
    return 0


def sincronizar_data(client: Any, tabela: str, dados: Union[pd.DataFrame, List[Registro]], chave: str,
                     escopo: Registro, data_nova: bool) -> None:
    """Sincroniza uma data. Se uma data inédita falhar no meio, desfaz a gravação parcial
    para que ela continue aparecendo como lacuna e seja refeita na próxima execução."""
    try:
        sincronizar(client, tabela, dados, chave, escopo=escopo)
    except Exception:
        if data_nova:
            consulta = client.table(tabela).delete()
            for col, val in escopo.items():
                consulta = consulta.eq(col, val)
            _executar(consulta)
        raise
