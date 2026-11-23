"""近所の化学物質：PRTR 個別事業所データ（環境省・経産省）から、
事業所ごとの化学物質の排出量を、住所・事業所名で探せるようにする。

ファイル形式は NITE「本紙・別紙・他業種のファイル構成について」の項目順に従う。
本紙の「届出者：代表者の氏名」は個人名なので読み込まない。"""
import csv
import datetime as dt
import io
import re
from collections import defaultdict

from lib import oc

PAGE = "https://www.env.go.jp/chemi/prtr/kaiji/"


def era_code(fy):
    return ("R%02d" % (fy - 2018)) if fy >= 2019 else ("H%02d" % (fy - 1988))


def latest_zip():
    html = oc.decode(oc.get(PAGE))
    urls = oc.links(PAGE, r"[RH]\d\dPRTRdata\.zip$", html)
    oc.check(urls, "PRTRデータのZIPリンクが見つかりません")

    def fy(u):
        m = re.search(r"([RH])(\d\d)PRTRdata", u)
        return (2018 if m.group(1) == "R" else 1988) + int(m.group(2))
    u = max(urls, key=fy)
    return u, fy(u)


def rows(item):
    name, b = item
    if name.lower().endswith((".xlsx", ".xls")):
        import pandas as pd
        df = pd.read_excel(io.BytesIO(b), header=None, dtype=str).fillna("")
        return [list(r) for r in df.itertuples(index=False)]
    text = oc.decode(b).replace("\r\n", "\n").replace("\r", "\n")
    return list(csv.reader(io.StringIO(text)))


def run():
    url, fy = latest_zip()
    oc.log("PRTR", fy, url)
    files = oc.unzip(oc.get(url, timeout=900, cache="prtr_%d.zip" % fy))
    oc.log("zip", [(k, len(v)) for k, v in files.items()][:20])
    def pick(word):
        hit = [(k, v) for k, v in files.items() if word in k and "TITLE" not in k.upper()]
        if hit:
            k, v = max(hit, key=lambda kv: len(kv[1]))  # 項目説明（TITLE）ではなく本体を選ぶ
            oc.log("file", k, len(v))
            return k, v
        raise oc.DataError("ZIP内に %s が見つかりません: %s" % (word, list(files)))
    honshi, besshi = rows(pick("本紙")), rows(pick("別紙"))
    oc.check(len(honshi) > 10000, "本紙の件数が少なすぎます(%d)" % len(honshi))

    fac = {}
    for r in honshi:
        if not r or not re.match(r"^[A-Z]?\d", r[0].strip()):
            continue  # 見出し行など
        if len(r) >= 23:      # 2023年度以降（法人番号あり）
            name, corp, fname, zipc, pref, city, town, emp, ind = r[10], r[11], r[13], r[15], r[16], r[17], r[18], r[19], r[20]
        elif len(r) == 22:    # 2022年度以前
            name, corp, fname, zipc, pref, city, town, emp, ind = r[10], "", r[12], r[14], r[15], r[16], r[17], r[18], r[19]
        else:
            raise oc.DataError("本紙の項目数が想定外です(%d)" % len(r))
        fac[r[0].strip()] = {"company": name.strip(), "corp": corp.strip(), "facility": fname.strip(),
                             "pref": pref.strip(), "city": city.strip(), "town": town.strip(),
                             "ind": ind.strip(), "sub": defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])}
    oc.check(len(fac) > 10000, "事業所数が少なすぎます(%d)" % len(fac))
    oc.check(sum(1 for f in fac.values() if f["pref"] in oc.PREF) / len(fac) > 0.95,
             "本紙の都道府県の列が想定の位置にありません")

    chem_total = defaultdict(lambda: [0.0, 0.0, 0.0, 0])  # 大気, 水, 土壌, 事業所数
    nrec = unknown = 0
    for r in besshi:
        if len(r) < 10 or not re.match(r"^[A-Z]?\d", r[0].strip()):
            continue
        oc.check(len(r) >= 16, "別紙の項目数が想定外です(%d)" % len(r))
        f = fac.get(r[0].strip())
        if f is None:
            unknown += 1
            continue
        if r[4].strip() != "1":       # 2 = mg-TEQ（ダイオキシン類）は kg と合算しない
            continue
        air, water, soil, land = (oc.num(r[i]) or 0 for i in (5, 6, 8, 9))
        chem = r[2].strip()
        s = f["sub"][chem]
        s[0] += air; s[1] += water; s[2] += soil; s[3] += land
        t = chem_total[chem]
        t[0] += air; t[1] += water; t[2] += soil; t[3] += 1
        nrec += 1
    oc.check(nrec > 50000, "別紙の件数が少なすぎます(%d)" % nrec)
    oc.check(unknown / max(nrec, 1) < 0.01, "本紙と別紙が対応しません(%d件)" % unknown)

    facrows = []
    for k, f in fac.items():
        air = sum(v[0] for v in f["sub"].values())
        water = sum(v[1] for v in f["sub"].values())
        soil = sum(v[2] for v in f["sub"].values())
        top = sorted(f["sub"].items(), key=lambda kv: kv[1][0] + kv[1][1] + kv[1][2], reverse=True)
        facrows.append({"facility": (f["company"] + " " + f["facility"]).strip(), "area": f["pref"] + f["city"],
                        "pref": f["pref"], "ind": f["ind"], "air": air, "water": water, "soil": soil,
                        "total": air + water + soil,
                        "top": "、".join(c for c, v in top[:3] if v[0] + v[1] + v[2] > 0),
                        "addr": f["pref"] + f["city"] + f["town"]})

    yr = "%d年度" % fy
    cols = [{"key": "facility", "label": "事業者・事業所"},
            {"key": "area", "label": "所在地"},
            {"key": "VAL", "label": "", "type": "num", "bar": True},
            {"key": "top", "label": "主な物質"},
            {"key": "ind", "label": "業種"}]
    method = ("PRTR制度で事業者が国に届け出た%sの排出量（kg/年）です。ダイオキシン類（単位 mg-TEQ）は合算していません。"
              "排出量は事業者が自ら算出した届出値で、量が多いことがただちに健康被害を意味するものではありません。"
              "物質ごとの毒性の強さは異なります。" % yr)

    def frank(rid, title, key, label, desc):
        rr = sorted([x for x in facrows if x[key] > 0], key=lambda x: x[key], reverse=True)[:500]
        c = [dict(x) for x in cols]
        c[2] = {"key": key, "label": label, "type": "num", "bar": True}
        return {"id": rid, "tab": title, "title": "%s（%s）" % (title, yr), "desc": desc, "rows": rr, "columns": c,
                "trend": oc.trend(rr, "ind", 50, "事業所", "か所"), "method": method,
                "share_label": "facility", "share_value": key}

    R = [frank("air", "大気への排出が多い事業所", "air", "大気へ(kg)", "煙突や換気などで空気中に出した量。"),
         frank("water", "川や海への排出が多い事業所", "water", "水域へ(kg)", "排水として川・湖・海に出した量。"),
         frank("soil", "土への排出が多い事業所", "soil", "土壌へ(kg)", "事業所の敷地の土に出した量（埋立処分は除く）。")]

    city = defaultdict(lambda: {"total": 0.0, "air": 0.0, "n": 0})
    for x in facrows:
        c = city[x["area"]]
        c["total"] += x["total"]; c["air"] += x["air"]; c["n"] += 1
    crow = sorted([{"area": k, **v} for k, v in city.items() if k], key=lambda x: x["total"], reverse=True)
    for x in crow:
        x["pref"] = oc.pref_of_address(x["area"])
    R.append({"id": "city", "tab": "市区町村別", "title": "化学物質の排出が多い市区町村（%s）" % yr,
              "desc": "市区町村内の届出事業所の排出量（大気・水域・土壌）の合計。", "rows": crow,
              "trend": oc.trend(crow, "pref", 50, "市区町村", "市区町村"),
              "columns": [{"key": "area", "label": "市区町村"},
                          {"key": "total", "label": "排出量計(kg)", "type": "num", "bar": True},
                          {"key": "air", "label": "うち大気(kg)", "type": "num"},
                          {"key": "n", "label": "届出事業所数", "type": "num"}],
              "method": method, "share_label": "area", "share_value": "total"})

    chrow = sorted([{"chem": k, "air": v[0], "water": v[1], "soil": v[2], "total": v[0] + v[1] + v[2], "n": v[3]}
                    for k, v in chem_total.items()], key=lambda x: x["total"], reverse=True)
    R.append({"id": "chem", "tab": "物質別", "title": "排出量が多い化学物質（%s）" % yr,
              "desc": "全国の届出事業所が出した量を物質ごとに合計。", "rows": chrow,
              "columns": [{"key": "chem", "label": "物質"},
                          {"key": "total", "label": "排出量計(kg)", "type": "num", "bar": True},
                          {"key": "air", "label": "大気", "type": "num"},
                          {"key": "water", "label": "水域", "type": "num"},
                          {"key": "n", "label": "届出事業所数", "type": "num"}],
              "method": method, "share_label": "chem", "share_value": "total"})

    search = [{"n": x["facility"], "s": x["addr"], "a": x["ind"] + " " + x["top"],
               "k": [["大気", "%s kg" % format(round(x["air"]), ",")], ["水域", "%s kg" % format(round(x["water"]), ",")],
                     ["主な物質", x["top"] or "—"]]}
              for x in sorted(facrows, key=lambda x: x["total"], reverse=True)]

    meta = {"data_period": yr,
            "stats": [{"label": "届出事業所", "value": len(fac), "unit": "か所"},
                      {"label": "大気への排出量の合計", "value": round(sum(x["air"] for x in facrows) / 1000, 1), "unit": "トン"},
                      {"label": "届出された物質", "value": len(chem_total), "unit": "種類"}],
            "sources": [{"name": "PRTR 個別事業所のデータ（%s）" % yr, "org": "環境省・経済産業省", "url": PAGE,
                         "license": "政府標準利用規約に準拠（出典を記載して加工・公開）", "retrieved": oc.today()}]}
    oc.write(meta, R, search=search)


if __name__ == "__main__":
    oc.main(run)
