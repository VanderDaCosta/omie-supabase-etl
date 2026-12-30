"""Testes da sincronização e da coleta com dados fictícios, sem acesso à rede."""

import copy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import comum  # noqa: E402


class Consulta:
    """Imita o pedaço do cliente do Supabase usado pelo projeto."""

    def __init__(self, banco, tabela):
        self.banco, self.tabela = banco, tabela
        self.acao, self.filtros, self.ordem, self.faixa = "select", [], [], None

    def select(self, _colunas):
        return self

    def delete(self):
        self.acao = "delete"
        return self

    def upsert(self, linhas, on_conflict):
        self.acao, self.linhas, self.chaves = "upsert", linhas, on_conflict.split(",")
        return self

    def eq(self, coluna, valor):
        self.filtros.append(lambda r: r.get(coluna) == valor)
        return self

    def in_(self, coluna, valores):
        self.filtros.append(lambda r: r.get(coluna) in valores)
        return self

    def order(self, coluna):
        self.ordem.append(coluna)
        return self

    def range(self, inicio, fim):
        self.faixa = slice(inicio, fim + 1)
        return self

    def execute(self):
        linhas = self.banco.tabelas.setdefault(self.tabela, [])
        if self.acao == "upsert":
            self.banco.gravacoes += 1
            if self.banco.gravacoes == self.banco.falhar_na_gravacao:
                raise RuntimeError("banco indisponível")
            for nova in self.linhas:
                atual = next((r for r in linhas if all(r[c] == nova[c] for c in self.chaves)), None)
                atual.update(nova) if atual else linhas.append(dict(nova))
            return SimpleNamespace(data=self.linhas)
        achadas = [r for r in linhas if all(f(r) for f in self.filtros)]
        if self.acao == "delete":
            self.banco.tabelas[self.tabela] = [r for r in linhas if r not in achadas]
        for coluna in reversed(self.ordem):
            achadas.sort(key=lambda r: r[coluna])
        return SimpleNamespace(data=achadas[self.faixa] if self.faixa else achadas)


class Banco:
    def __init__(self):
        self.tabelas, self.gravacoes, self.falhar_na_gravacao = {}, 0, None

    def table(self, nome):
        return Consulta(self, nome)

    def linhas(self):
        return sorted(copy.deepcopy(self.tabelas.get("t", [])), key=lambda r: r["id"])


def exemplo(n):
    return [{"id": i, "nome": f"Item {i}"} for i in range(1, n + 1)]


@pytest.fixture
def banco():
    b = Banco()
    comum.sincronizar(b, "t", exemplo(1200), "id")
    return b


@pytest.fixture(autouse=True)
def sem_espera_nem_ambiente(monkeypatch):
    monkeypatch.setattr(comum.time, "sleep", lambda _s: None)
    monkeypatch.delenv("SYNC_MAX_REMOCAO_PCT", raising=False)


def test_rodar_de_novo_nao_muda_nada(banco):
    antes = banco.linhas()
    comum.sincronizar(banco, "t", list(reversed(exemplo(1200))), "id")
    assert banco.linhas() == antes and len(antes) == 1200


def test_atualiza_insere_e_remove(banco):
    dados = exemplo(1201)[1:]
    dados[0]["nome"] = "Alterado"
    comum.sincronizar(banco, "t", dados, "id")
    assert banco.linhas() == dados


def test_coleta_parcial_nao_remove(banco):
    comum.sincronizar(banco, "t", exemplo(3), "id", remover_ausentes=False)
    assert len(banco.linhas()) == 1200


@pytest.mark.parametrize("restantes", [0, 100])
def test_trava_de_remocao_em_massa(banco, restantes):
    with pytest.raises(RuntimeError, match="seriam removidos"):
        comum.sincronizar(banco, "t", exemplo(restantes), "id")
    assert len(banco.linhas()) == 1200


def test_remocao_em_massa_autorizada(banco, monkeypatch):
    monkeypatch.setenv("SYNC_MAX_REMOCAO_PCT", "100")
    comum.sincronizar(banco, "t", exemplo(100), "id")
    assert banco.linhas() == exemplo(100)


def test_banco_cai_no_meio_e_nada_some(banco):
    antes = banco.linhas()
    banco.falhar_na_gravacao = banco.gravacoes + 2
    with pytest.raises(RuntimeError, match="indisponível"):
        comum.sincronizar(banco, "t", exemplo(1100), "id")
    assert banco.linhas() == antes


def test_ids_repetidos_ficam_unicos_e_estaveis():
    linhas = [{"id": "1", "categ": "A", "v": 1}, {"id": "1", "categ": "B", "v": 2}, {"id": "2", "categ": "A", "v": 3}]
    ids = lambda ls: sorted(r["id"] for r in comum.garantir_ids_unicos(ls, "id", "categ"))
    assert ids(linhas) == ids(linhas[::-1]) == ["1|A", "1|B", "2"]


def paginas(monkeypatch, respostas):
    monkeypatch.setattr(comum, "post_omie", lambda _url, p: respostas[p["param"][0]["pagina"] - 1])
    return lambda: comum.coletar_paginas("url", "Listar", "chave", "segredo", "itens")


def test_junta_todas_as_paginas(monkeypatch):
    coletar = paginas(monkeypatch, [
        {"itens": [1, 2], "total_de_paginas": 2, "total_de_registros": 3},
        {"itens": [3], "total_de_paginas": 2, "total_de_registros": 3},
    ])
    assert coletar() == [1, 2, 3]


@pytest.mark.parametrize("segunda", [None, {"itens": [3], "total_de_paginas": 2, "total_de_registros": 4}])
def test_pagina_faltando_vira_erro(monkeypatch, segunda):
    coletar = paginas(monkeypatch, [{"itens": [1, 2], "total_de_paginas": 2, "total_de_registros": 4}, segunda])
    with pytest.raises(comum.ColetaIncompleta):
        coletar()


def test_chave_bloqueada_nao_insiste(monkeypatch):
    chamadas = []

    def post(*_a, **_k):
        chamadas.append(1)
        return SimpleNamespace(status_code=425, json=lambda: {"faultstring": "Chave bloqueada por consumo indevido"})

    monkeypatch.setattr(comum.requests, "post", post)
    with pytest.raises(comum.ColetaIncompleta):
        comum.post_omie("url", {"call": "Listar"})
    assert len(chamadas) == 1
