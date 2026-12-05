"""Standalone, offline HTML artifact; no remote assets or script execution."""
from html import escape


def cell(value):
    return escape("" if value is None else str(value), quote=True)


def fmt(n):
    return "н/д" if n is None else f"{n:,}".replace(",", " ")


def render(report, limit=80):
    metrics = {"expected_minor": "Ожидалось", "leakage_minor": "Недоначисление",
               "overcharge_minor": "Переначисление", "unlinked_invoice_minor": "Не привязано",
               "unrated_invoice_minor": "Без тарифа"}
    labels = {"MISSING_INVOICE_LINE": "Нет строки счёта", "MULTIPLE_INVOICE_LINES": "Несколько строк",
              "OWNER_OR_CURRENCY_MISMATCH": "Чужой аккаунт или валюта", "ORPHAN_INVOICE_LINE": "Нет события",
              "QUANTITY_DRIFT": "Расхождение объёма", "RATE_DRIFT": "Расхождение ставки",
              "UNKNOWN_RATE": "Неизвестный тариф", "WRONG_BILLING_PERIOD": "Другой период"}
    cards = "".join(f"<article><small>{cell(currency)} · {label}</small><strong>{fmt(row[key])}</strong></article>"
                    for currency, row in report["currencies"].items() for key, label in metrics.items())
    accounts = sorted(report["accounts"], key=lambda r: (-r["leakage_minor"], r["account"], r["currency"]))
    table = "".join(f"<tr><td>{cell(a['account'])}</td><td>{cell(a['currency'])}</td>"
                    f"<td>{fmt(a['leakage_minor'])}</td><td>{fmt(a['overcharge_minor'])}</td>"
                    f"<td>{fmt(a['unlinked_invoice_minor'])}</td></tr>" for a in accounts[:limit])
    findings = sorted(report["findings"], key=lambda f: (-abs(f["delta_minor"] or 0), f["event"]["event_id"]))
    evidence = []
    for row in findings[:limit]:
        e = row["event"]
        links = "".join("<li>" + cell(line["line_id"]) + " · счёт " + cell(line["invoice_id"]) + " · "
                        + fmt(line["amount_minor"]) + " " + cell(line["currency"]) + "</li>"
                        for line in row["invoice_lines"])
        evidence.append(f"<details><summary>{cell(e['event_id'])} · {cell(', '.join(labels[k] for k in row['flags']))}</summary>"
                        f"<p>Дата: {cell(e.get('day')) or 'н/д'} · тариф: {cell(e.get('revision')) or 'н/д'} · "
                        f"ожидалось: {fmt(row['expected_minor'])} · найдено: {fmt(row['matched_invoice_minor'])} · "
                        f"дельта: {fmt(row['delta_minor'])}</p><ul>{links or '<li>Подходящих строк нет</li>'}</ul></details>")
    flags = " · ".join(cell(labels[k]) + ": " + fmt(n) for k, n in report["flags"].items())
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>UsageLedger · Сверка начислений</title>
<style>
:root{{color-scheme:dark;--lime:#b7f397;--muted:#b4c4b9}}*{{box-sizing:border-box}}body{{margin:0;background:#101a17;color:#eef8f1;font:16px/1.5 system-ui,sans-serif}}main{{width:min(1100px,94%);margin:40px auto}}header{{padding:2rem;border-radius:18px;background:linear-gradient(120deg,#1c3228,#1a201b);border:1px solid #36503f}}h1{{font-size:clamp(2rem,5vw,4rem);line-height:1.08;margin:.4em 0}}header small{{color:var(--lime);letter-spacing:2px}}p,small{{color:var(--muted)}}.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:.7rem;margin:1rem 0}}article,section{{padding:1rem;background:#1a2b23;border:1px solid #36503f;border-radius:12px}}article strong{{display:block;color:var(--lime);font-size:1.75rem}}section{{margin-bottom:1rem;overflow:auto}}table{{width:100%;border-collapse:collapse}}th,td{{padding:.65rem;text-align:left;border-bottom:1px solid #36503f}}details{{padding:.65rem 0;border-bottom:1px solid #36503f}}summary{{cursor:pointer;color:var(--lime)}}li{{overflow-wrap:anywhere}}
</style>
<main><header><small>USAGELEDGER / OFFLINE REVIEW</small><h1>Где расходятся использование и счёт?</h1>
<p>Период {cell(report['period'])} · {fmt(report['events_seen'])} событий. Суммы в минимальных денежных единицах, например RUB в копейках.</p></header>
<div class="cards">{cards}</div><section><h2>По клиентам</h2><p>До {limit} из {len(accounts)} сочетаний клиента и валюты. Недоначисления и переначисления не взаимозачтены.</p>
<table><thead><tr><th>Клиент</th><th>Валюта</th><th>Недоначисление</th><th>Переначисление</th><th>Не привязано</th></tr></thead>
<tbody>{table}</tbody></table></section><section><h2>Доказательства</h2><p>{flags or 'Нет выявленных расхождений'}</p>
<p>До {limit} из {len(findings)} строк. Полный список находится в JSON-отчёте.</p>{''.join(evidence)}</section></main></html>"""
