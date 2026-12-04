#!/usr/bin/env python3
"""
ABB LEAGUE 2026 — atualizador automático.

Lê a API pública do Cartola FC para cada time da liga, captura a pontuação
da rodada corrente (e histórico) e regenera o data.json que o site consome.

A liga é definida em teams.json (id + nome de cada time), extraído da planilha.

Como funciona a API do Cartola (endpoints públicos usados pela sua planilha):
  - https://api.cartolafc.globo.com/mercado/status   -> rodada_atual, status_mercado
  - https://api.cartolafc.globo.com/time/id/{ID}/{RODADA} -> pontuação do time naquela rodada
  - https://api.cartolafc.globo.com/atletas/pontuados -> parciais ao vivo (rodada em andamento)

IMPORTANTE sobre autenticação:
  O endpoint /time/id/{id}/{rodada} de rodadas ENCERRADAS é público.
  Para ler a rodada AINDA EM ANDAMENTO de outro usuário, o Cartola pede o
  cabeçalho X-GLB-Token (token GLBID de uma conta logada). Coloque-o na
  variável de ambiente GLB_TOKEN (no GitHub: Settings > Secrets). Sem token,
  o script ainda consolida todas as rodadas já fechadas.
"""

import os, json, time, sys
from datetime import datetime, timezone
import urllib.request, urllib.error

API = "https://api.cartolafc.globo.com"
HERE = os.path.dirname(os.path.abspath(__file__))
TEAMS_FILE = os.path.join(HERE, "teams.json")
OUT_FILE = os.path.join(HERE, "site", "data.json")
TOTAL_ROUNDS = 38
GLB_TOKEN = os.environ.get("GLB_TOKEN", "").strip()

# Status do mercado (conforme a API do Cartola):
#   1 = ABERTO  -> período entre rodadas; "rodada_atual" é a rodada PARA A QUAL
#                  as escalações estão sendo feitas, ela ainda NÃO foi disputada.
#   2 = FECHADO -> a rodada "rodada_atual" está em andamento (ou acabou de fechar).
MERCADO_ABERTO = 1
MERCADO_FECHADO = 2


def http_get(url, retries=3):
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
    if GLB_TOKEN:
        headers["X-GLB-Token"] = GLB_TOKEN
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (404, 401):
                return None
            time.sleep(1.5 * (attempt + 1))
        except Exception:
            time.sleep(1.5 * (attempt + 1))
    return None


def market_status():
    d = http_get(f"{API}/mercado/status")
    if not d:
        return None, None
    return d.get("rodada_atual"), d.get("status_mercado")


def team_round_score(team_id, rnd):
    """Pontuação de um time numa rodada específica (rodadas fechadas são públicas)."""
    d = http_get(f"{API}/time/id/{team_id}/{rnd}")
    if not d:
        return None
    pts = d.get("pontos")
    if pts is None and isinstance(d.get("time"), dict):
        pts = d["time"].get("pontos")
    try:
        return round(float(pts), 2) if pts is not None else None
    except (TypeError, ValueError):
        return None


def round_months():
    """Mês (1-12) em que cada rodada foi/será disputada, lido da API do Cartola.
    Usa o endpoint /rodadas, que traz inicio/fim de cada rodada. Retorna {rnd: mes}."""
    d = http_get(f"{API}/rodadas")
    out = {}
    if isinstance(d, list):
        for item in d:
            try:
                rid = int(item.get("rodada_id"))
                # campos possíveis: 'inicio', 'fim', 'data' (formato 'YYYY-MM-DD HH:MM:SS')
                raw = item.get("inicio") or item.get("fim") or item.get("data")
                if rid and raw:
                    # mês é o caractere 6-7 de 'YYYY-MM-...'
                    mes = int(str(raw)[5:7])
                    if 1 <= mes <= 12:
                        out[str(rid)] = mes
            except (TypeError, ValueError):
                continue
    return out


def main():
    if not os.path.exists(TEAMS_FILE):
        print("ERRO: teams.json não encontrado.", file=sys.stderr)
        sys.exit(1)
    teams_meta = json.load(open(TEAMS_FILE, encoding="utf-8"))

    rodada_atual, status = market_status()
    if not rodada_atual:
        # fallback: tenta preservar o data.json existente
        rodada_atual = TOTAL_ROUNDS
        status = None
    rodada_atual = int(rodada_atual)

    # BUG CORRIGIDO: quando o mercado está ABERTO (status 1), "rodada_atual"
    # ainda não foi disputada — é a rodada para a qual os times estão sendo
    # escalados agora. Buscar a pontuação dela nesse momento faz a API
    # devolver um valor obsoleto (repete a pontuação da rodada anterior),
    # o que duplicava a pontuação de todos os participantes assim que uma
    # rodada fechava. Só tratamos a rodada atual como "jogável" quando o
    # mercado está FECHADO (rodada em andamento ou recém-encerrada).
    if status == MERCADO_ABERTO:
        last_to_fetch = min(rodada_atual - 1, TOTAL_ROUNDS)
    else:
        last_to_fetch = min(rodada_atual, TOTAL_ROUNDS)
    last_to_fetch = max(last_to_fetch, 0)

    teams_out = []
    for t in teams_meta:
        scores = [None] * TOTAL_ROUNDS
        patrimonio = None
        for rnd in range(1, last_to_fetch + 1):
            d = http_get(f"{API}/time/id/{t['id']}/{rnd}")
            if d:
                pts = d.get("pontos")
                if pts is None and isinstance(d.get("time"), dict):
                    pts = d["time"].get("pontos")
                try:
                    scores[rnd - 1] = round(float(pts), 2) if pts is not None else None
                except (TypeError, ValueError):
                    scores[rnd - 1] = None
                # patrimônio: pega o mais recente disponível
                pat = d.get("patrimonio")
                if pat is None and isinstance(d.get("time"), dict):
                    pat = d["time"].get("patrimonio")
                if pat is not None:
                    try:
                        patrimonio = round(float(pat), 2)
                    except (TypeError, ValueError):
                        pass
            time.sleep(0.05)  # gentileza com a API
        team_obj = {"id": t["id"], "name": t["name"], "scores": scores}
        if patrimonio is not None:
            team_obj["patrimonio"] = patrimonio
        teams_out.append(team_obj)
        print(f"  ok: {t['name']}")

    # PROTEÇÃO CONTRA RODADA "FANTASMA": enquanto a rodada está em andamento
    # (mercado FECHADO, status 2), o endpoint público /time/id/{id}/{rodada}
    # devolve a pontuação da rodada ANTERIOR. Resultado: a última rodada aparecia
    # com a mesma pontuação da penúltima para todos os 67 times (aconteceu nas
    # rodadas 35, 36, 37 e 38). É impossível todos os times repetirem exatamente
    # a mesma pontuação de verdade, então nesse caso a rodada é descartada até a
    # API publicar os números oficiais.
    for rnd in range(last_to_fetch, 1, -1):
        cur = [tm["scores"][rnd - 1] for tm in teams_out]
        prev = [tm["scores"][rnd - 2] for tm in teams_out]
        pares = [(c, p) for c, p in zip(cur, prev) if c is not None and p is not None]
        if pares and all(c == p for c, p in pares):
            print(f"  aviso: rodada {rnd} idêntica à {rnd - 1} (ainda em andamento) — descartada")
            for tm in teams_out:
                tm["scores"][rnd - 1] = None
        else:
            break

    # última rodada com qualquer dado
    last_round = 0
    for rnd in range(TOTAL_ROUNDS):
        if any(tm["scores"][rnd] is not None for tm in teams_out):
            last_round = rnd + 1

    # mês real de cada rodada (da API). Se a API não responder, o site usa o fallback do calendário.
    rmonths = round_months()

    out = {
        "season": 2026,
        "league": "ABB LEAGUE 2026",
        "total_rounds": TOTAL_ROUNDS,
        "last_round": last_round,
        "market_status": status,
        "updated": datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC"),
        "teams": teams_out,
    }
    if rmonths:
        out["round_months"] = rmonths

    # Preserva a estrutura de copas (grupos/chaveamentos) já existente no data.json.
    # As pontuações são recalculadas no site a partir de "teams"; aqui só mantemos
    # quem está em cada confronto, que vem da planilha (extract_cups.py).
    if os.path.exists(OUT_FILE):
        try:
            prev = json.load(open(OUT_FILE, encoding="utf-8"))
            if isinstance(prev, dict) and prev.get("cups"):
                out["cups"] = prev["cups"]
            # Hall of Fame é histórico (temporadas 2012+) e não vem da API do Cartola;
            # preserva o que já está no data.json a cada atualização automática.
            if isinstance(prev, dict) and prev.get("hall_of_fame"):
                out["hall_of_fame"] = prev["hall_of_fame"]
            # se a API não trouxe meses agora, preserva os que já existiam
            if not rmonths and isinstance(prev, dict) and prev.get("round_months"):
                out["round_months"] = prev["round_months"]
        except Exception:
            pass

    os.makedirs(os.path.dirname(OUT_FILE), exist_ok=True)
    json.dump(out, open(OUT_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"\ndata.json gerado · {len(teams_out)} times · rodada {last_round}")


if __name__ == "__main__":
    main()
