#!/usr/bin/env python3
"""Compara duas execuções da PoC: o que aconteceu com as transações PENDING da primeira?

Imprime só contagens (nenhuma descrição ou valor).

Uso:
  python3 poc/comparar_pendentes.py ~/.local/share/financetracker/poc/<antes> \
                                    ~/.local/share/financetracker/poc/<depois>
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def load_txs(folder: Path) -> dict[str, dict]:
    txs: dict[str, dict] = {}
    for f in folder.glob("transactions-*.json"):
        for t in json.loads(f.read_text()):
            txs[t["id"]] = t
    return txs


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    before, after = (load_txs(Path(p).expanduser()) for p in sys.argv[1:])
    pending = {i: t for i, t in before.items() if t.get("status") == "PENDING"}
    print(f"PENDING na 1ª execução: {len(pending)}")
    fate = Counter()
    changed = Counter()
    for i, t in pending.items():
        if i not in after:
            fate["sumiu (id não existe mais)"] += 1
            continue
        t2 = after[i]
        fate[f"mesmo id, agora {t2.get('status')}"] += 1
        for field in ("amount", "date", "description"):
            if t.get(field) != t2.get(field):
                changed[field] += 1
        if (t.get("creditCardMetadata") or {}).get("billId") != (
            t2.get("creditCardMetadata") or {}
        ).get("billId"):
            changed["billId"] += 1
    for k, v in fate.most_common():
        print(f"  {k}: {v}")
    if changed:
        print("  campos alterados entre as execuções:", dict(changed))

    new_ids = set(after) - set(before)
    vanished = fate["sumiu (id não existe mais)"]
    if vanished and new_ids:
        # Pendentes que sumiram podem ter reaparecido com outro id: casa por valor + data da compra.
        def key(t: dict) -> tuple:
            m = t.get("creditCardMetadata") or {}
            return (round(t.get("amount", 0), 2), (m.get("purchaseDate") or t.get("date", ""))[:10])

        new_keys = Counter(key(after[i]) for i in new_ids)
        rematched = sum(1 for i, t in pending.items() if i not in after and new_keys[key(t)] > 0)
        print(f"  dos que sumiram, {rematched} têm um novo id com mesmo valor e data (provável troca de id)")
    print(f"ids novos na 2ª execução: {len(new_ids)} | ids que sumiram no total: "
          f"{len(set(before) - set(after))}")


if __name__ == "__main__":
    main()
