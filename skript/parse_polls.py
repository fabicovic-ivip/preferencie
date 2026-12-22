#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Parse Slovak opinion-poll data transcribed from Wikipedia into a clean dataset."""
import re, json, sys, datetime, csv, os

# koreň priečinka Preferencie (skript býva v podpriečinku skript/)
BASE = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RAW  = os.path.join(BASE, "zdrojove_data")

MONTHS = {m: i+1 for i, m in enumerate(
    ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"])}
MONTHS.update({"June":6,"July":7,"February":2,"January":1,"March":3,"April":4,
               "August":8,"September":9,"October":10,"November":11,"December":12})

def parse_date_range(s, default_year=None):
    s = s.replace("–","-").replace("—","-").strip()
    # forms: "15-20 May 2026", "30 Apr-4 May 2025", "27 Oct-1 Nov 2024", "Mar 2023", "12 Mar 2023", "29 February 2020", "1 Apr-6 May 2023"
    m = re.match(r"^(\d{1,2})-(\d{1,2}) (\w+) (\d{4})$", s)
    if m:
        d1,d2,mo,y = m.groups(); mo=MONTHS[mo]; y=int(y)
        return (datetime.date(y,mo,int(d1)), datetime.date(y,mo,int(d2)))
    m = re.match(r"^(\d{1,2}) (\w+)-(\d{1,2}) (\w+) (\d{4})$", s)
    if m:
        d1,mo1,d2,mo2,y = m.groups(); y=int(y)
        mo1,mo2 = MONTHS[mo1],MONTHS[mo2]
        y1 = y-1 if mo1>mo2 else y
        return (datetime.date(y1,mo1,int(d1)), datetime.date(y,mo2,int(d2)))
    m = re.match(r"^(\d{1,2}) (\w+) (\d{4})$", s)
    if m:
        d,mo,y = m.groups()
        dt = datetime.date(int(y), MONTHS[mo], int(d)); return (dt,dt)
    m = re.match(r"^(\w+) (\d{4})$", s)
    if m:
        mo,y = m.groups()
        dt = datetime.date(int(y), MONTHS[mo], 15); return (dt,dt)
    raise ValueError("date? "+s)

def parse_cell(tok):
    """'3.9@2' -> (3.9, 2, False) ; '–' -> (None, 1, False) ; '!4.0' -> (4.0, 1, True).
    Predpona '!' znamena, ze hodnota v zdroji nie je na rovnakej zakladni ako zvysok riadku
    (stlpec Others u niektorych agentur 2021-2022 zahrna aj nerozhodnutych) — do datasetu
    sa nezapisuje, ale jej rozpatie sa pocita. Zoznam a doklady: QA_report.md, sekcia B."""
    t = tok.strip()
    span = 1
    skip = False
    if t.startswith("!"):
        skip = True
        t = t[1:].strip()
    if "@" in t:
        t, s = t.split("@", 1)
        span = int(s)
        t = t.strip()
    if t in ("–", "—", "-", "", "—N/a", "N/a"):
        return None, span, skip
    if t.lower() == "tie":
        return "TIE", span, skip
    t = t.replace("%", "").strip()
    v = t.split()[0].replace(",", ".")
    try:
        return float(v), span, skip
    except ValueError:
        return None, span, skip

def load_rows(path):
    """Vracia zoznam ('SECTION', nazov) / (agentura, datum, vzorka, cells).
    cells = [(hodnota, rozpatie, preskocit), ...]. COLS jednotlivych sekcii sa vracia zvlast."""
    rows = []
    cols = {}
    cur = None
    for ln in open(path, encoding="utf-8"):
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            if ln.startswith("# SECTION"):
                cur = ln.split()[-1]
                rows.append(("SECTION", cur))
            elif ln.startswith("# COLS:"):
                cols[cur] = ln.split(":", 1)[1].split()
            continue
        head, rest = ln.split(":", 1)
        parts = [p.strip() for p in rest.split(";")]
        cells = [parse_cell(p) for p in parts[2:]]
        rows.append((head.strip(), parts[0], parts[1] if len(parts) > 1 else "", cells))
    return rows, cols

# ---- listove stlpce -> stlpce datasetu -------------------------------------
# Jedna bunka, ktora pokryva viac listovych stlpcov, sa neda rozdelit. Kam hodnota patri,
# je dane entitou, ktora v tom mesiaci realne existovala / bola merana; nie je to odhad,
# ale rozhodnutie doslovne prevzate z overenych riadkov v QA_report.md, sekcia A.
SPAN_MAP = {
    ("olano", "zl"):          "olano",  # koalicia OLaNO (ZL do nej vstupila)
    ("smk", "mko"):           "ali",    # Aliancia / Szovetseg
    ("smk", "mko", "mh"):     "ali",    # Aliancia vratane Most-Hidu
    ("mh", "modri"):          "mh",     # Most-Hid + Modri, rozdelit sa neda
    ("modri", "dem"):         "modri",  # Demokrati vtedy este neexistovali
    ("dv", "hlas"):           "hlas",   # Dobra volba sa samostatne neuvadzala
    ("ps", "spolu"):          "ps",     # koalicia PS-SPOLU
    ("mh", "smk", "os"):      "ali",    # sekcia B: ALI cez tri podstlpce
    ("smk", "os", "mh"):      "ali",    # sekcia C: ALI cez tri podstlpce
    ("mf", "smk", "os"):      "ali",    # sekcia C do 3/2020: madarsky blok
}
# Jednotlive listove stlpce, ktore sa v datasete volaju inak.
LEAF_MAP = {"smk": "ali", "mko": "ali"}
# Listove stlpce, ktore sa pripocitavaju do 'oth'.
LEAF_TO_OTH = {"os", "x1"}
# Listove stlpce, ktore sa zahadzuju.
LEAF_DROP = {"lead"}

def expand(cells, cols, where):
    """Rozbali @N a priradi hodnoty zlava doprava. Sucet rozpati musi presne sediet."""
    span = sum(n for _, n, _ in cells)
    if span != len(cols):
        raise SystemExit(f"CHYBA {where}: sucet rozpati {span} != {len(cols)} stlpcov v # COLS")
    rec = {}
    i = 0
    for val, n, skip in cells:
        leaves = tuple(cols[i:i + n])
        i += n
        if val is None or val == "TIE" or skip:
            continue
        if n == 1:
            leaf = leaves[0]
            if leaf in LEAF_DROP:
                continue
            if leaf in LEAF_TO_OTH:
                rec["oth"] = round(rec.get("oth", 0.0) + val, 2)
                continue
            col = LEAF_MAP.get(leaf, leaf)
        else:
            if leaves not in SPAN_MAP:
                raise SystemExit(f"CHYBA {where}: nezname zlucenie stlpcov {leaves}")
            col = SPAN_MAP[leaves]
        if col in rec and col != "oth":
            raise SystemExit(f"CHYBA {where}: stlpec {col} priradeny dvakrat")
        rec[col] = val
    return rec

# ---------------- File 1: next election (Oct 2023 - present) ----------------
F1_COLS = ["smer","ps","hlas","olano","zl","ku","kdh","sas","sns","rep","ali","dem","sr","lsns","oth","lead"]

def parse_file1():
    rows, _ = load_rows(f"{RAW}/raw_next_election.txt")
    out=[]; problems=[]
    for row in rows:
        if row[0]=="SECTION": continue
        head, date_s, sample, cells = row
        vals=[v for v,_,_ in cells]
        n=len(vals)
        rec=dict.fromkeys(F1_COLS, None)
        if n==16:
            for c,v in zip(F1_COLS, vals): rec[c]=v
        elif n==14:
            cols=[c for c in F1_COLS if c not in ("zl","ku")]
            for c,v in zip(cols, vals): rec[c]=v
        elif n==15:
            # one of zl/ku present at position 4
            x=vals[4]
            key = "zl" if (x is not None and x>=1.4) else "ku"
            cols=["smer","ps","hlas","olano",key,"kdh","sas","sns","rep","ali","dem","sr","lsns","oth","lead"]
            for c,v in zip(cols, vals): rec[c]=v
        else:
            problems.append((head,date_s,"badcount",n)); continue
        # validation
        parties=[rec[c] for c in F1_COLS if c not in ("oth","lead") and rec[c] is not None]
        tot=sum(parties)+(rec["oth"] or 0)
        lead=rec["lead"]
        srt=sorted(parties, reverse=True)
        ndash=sum(1 for v in vals if v is None)
        ok_sum = (100-3.5-2.5*ndash)<=tot<=101.5
        ok_lead = (lead=="TIE" and abs(srt[0]-srt[1])<0.05) or \
                  (isinstance(lead,float) and abs((srt[0]-srt[1])-lead)<0.16) or lead is None
        if not (ok_sum and ok_lead):
            problems.append((head,date_s,"failcheck",n,round(tot,1),lead)); continue
        d1,d2 = parse_date_range(date_s)
        typ = "election" if "election" in head.lower() else "poll"
        out.append(dict(agency=head, d1=d1, d2=d2, sample=sample, typ=typ,
                        vals={c:rec[c] for c in F1_COLS if c not in ("lead",) and rec[c] is not None}))
    return out, problems

# ---------------- File 2: 2020-2023 (sekcie A, B, C) ----------------
def parse_file2():
    return _parse_sections(f"{RAW}/raw_2023_election.txt")

# ---------------- File 3: 2016-2020 (sekcie SA, SB) ----------------
def parse_file3():
    return _parse_sections(f"{RAW}/raw_2020_election.txt")

def _parse_sections(path):
    rows, cols = load_rows(path)
    out=[]; problems=[]; section=None
    for row in rows:
        if row[0]=="SECTION": section=row[1]; continue
        head, date_s, sample, cells = row
        d1,d2 = parse_date_range(date_s)
        rec = expand(cells, cols[section], f"{os.path.basename(path)} [{section}] {head} {date_s}")
        typ = "election" if "election" in head.lower() else "poll"
        out.append(dict(agency=head, d1=d1, d2=d2, sample=sample, typ=typ, vals=rec))
    return out, problems


# ---------------- Extra polls (Infostat + newest, from press sources) ----------------
def D(s): return datetime.date.fromisoformat(s)
EXTRA = [
 dict(agency="Infostat", d1=D("2025-01-27"), d2=D("2025-01-31"), sample="1,098", typ="poll",
      vals=dict(ps=24.6, smer=22.7, hlas=13.7, kdh=8.7, rep=5.2, ali=4.9, olano=3.9, dem=3.8, sas=3.2, sns=3.1, sr=1.7)),
 dict(agency="Infostat", d1=D("2025-02-21"), d2=D("2025-02-28"), sample="1,132", typ="poll",
      vals=dict(ps=24.8, smer=22.5, hlas=11.5, kdh=8.4, rep=6.6, dem=5.0, sas=4.3, ali=4.2, olano=3.4, sr=2.8, sns=1.5)),
 dict(agency="Infostat", d1=D("2025-05-12"), d2=D("2025-05-16"), sample="652", typ="poll",
      vals=dict(hlas=14.4, kdh=8.3, rep=5.0, sas=4.7, dem=4.7, olano=4.4, sns=3.5, ali=3.2, sr=2.4)),  # PS a Smer nezverejnene presne (PS 1., naskok ~5 b.)
 dict(agency="Infostat", d1=D("2025-11-03"), d2=D("2025-11-07"), sample="1,109", typ="poll",
      vals=dict(ps=21.1, smer=16.7, hlas=11.5, kdh=9.1, rep=7.8, sas=7.0, dem=6.0, olano=6.0, ali=5.0, sns=3.0, sr=2.3, oth=1.1)),
 # Infostat január 2026 — PDF tlačová správa CSV pri Infostate (v datasete predtým chýbal)
 dict(agency="Infostat", d1=D("2026-01-12"), d2=D("2026-01-16"), sample="1,085", typ="poll",
      vals=dict(ps=22.2, smer=17.5, rep=11.6, hlas=9.9, kdh=8.8, sas=6.2, olano=5.2, dem=4.1,
                ali=3.5, sns=2.7, sr=2.1)),
 # Infostat marec 2026 — PDF tlačová správa (v datasete predtým chýbal); Právo na pravdu 1,0 % je v oth
 dict(agency="Infostat", d1=D("2026-03-09"), d2=D("2026-03-13"), sample="1,159", typ="poll",
      vals=dict(ps=21.1, smer=20.2, rep=9.7, kdh=9.4, hlas=8.3, sas=7.0, dem=5.5, olano=4.0,
                ali=3.8, sns=3.3, sr=1.4)),
 dict(agency="Infostat", d1=D("2026-05-11"), d2=D("2026-05-15"), sample="1,003", typ="poll",
      vals=dict(ps=22.2, smer=18.4, rep=9.8, hlas=9.0, kdh=8.9, olano=7.6, sas=7.3, dem=4.3, ali=3.5, sns=2.5)),
 dict(agency="Infostat", d1=D("2026-06-01"), d2=D("2026-06-05"), sample="1,020", typ="poll",
      vals=dict(smer=19.8, ps=18.6, kdh=9.9, hlas=9.4, rep=8.7, sas=8.1, olano=6.9, dem=4.5, ali=4.1, sr=3.5, lsns=2.0, oth=1.5)),
 # --- máj–júl 2026 (zdroje: STVR/TASR, SME/SITA, NMS) ---
 dict(agency="AKO", d1=D("2026-05-14"), d2=D("2026-05-21"), sample="1,000", typ="poll",
      vals=dict(ps=19.7, smer=18.9, rep=9.1, hlas=8.9, sas=8.6, olano=8.2, kdh=7.9, dem=5.1,
                sns=4.8, ali=4.0, sr=2.2, oth=2.6)),
 dict(agency="NMS", d1=D("2026-06-03"), d2=D("2026-06-08"), sample="1,002", typ="poll",
      vals=dict(ps=19.7, smer=16.4, rep=12.9, olano=8.3, sas=7.4, hlas=7.2, dem=5.5, kdh=4.8,
                ali=4.5, sr=3.1, zl=2.9, sns=2.4, oth=2.7)),
 dict(agency="AKO", d1=D("2026-06-10"), d2=D("2026-06-18"), sample="1,000", typ="poll",
      vals=dict(ps=20.0, smer=18.6, rep=9.5, hlas=8.6, sas=8.4, kdh=8.0, olano=7.3, dem=6.2,
                sns=4.9, ali=3.2, sr=2.5, oth=2.6)),
 dict(agency="Ipsos", d1=D("2026-06-17"), d2=D("2026-06-23"), sample="1,035", typ="poll",
      vals=dict(ps=20.2, smer=19.0, rep=10.0, sas=8.8, olano=7.3, hlas=6.8, kdh=6.5, dem=5.1,
                ali=4.7, sns=3.4, sr=2.8, oth=2.3)),
 dict(agency="Focus", d1=D("2026-06-22"), d2=D("2026-06-29"), sample="1,027", typ="poll",
      vals=dict(ps=18.1, smer=17.7, rep=11.6, olano=9.0, hlas=8.0, sas=7.0, kdh=6.7, dem=4.8,
                sns=4.2, ali=3.9, sr=2.8)),
 # SANEP júl 2026 — pre ta3 (zber 13.–19. 7., n=2150); v článku „vyše 67 %“ deklarovalo účasť,
 # nepresná hodnota, preto sa do stĺpca ucast nezapisuje
 dict(agency="SANEP", d1=D("2026-07-13"), d2=D("2026-07-19"), sample="2,150", typ="poll",
      vals=dict(smer=19.6, ps=18.1, rep=11.6, olano=8.2, sas=7.7, hlas=7.6, kdh=6.3, dem=5.6,
                ali=4.6, sns=4.5)),
 # SANEP august 2026 — pre ta3 (zber 12.–18. 8., n=2300). Medzimesačné zmeny uvádzané v článku
 # (Smer -0,4 · PS +0,4 · Republika +0,6) presne sedia s júlovým riadkom SANEP v datasete.
 # Rozhodnutých 67,9 % · nevie 14,3 % · nešlo by 17,8 %; agentúra nezverejnila Právo na pravdu.
 dict(agency="SANEP", d1=D("2026-08-12"), d2=D("2026-08-18"), sample="2,300", typ="poll",
      vals=dict(smer=19.2, ps=18.5, rep=12.2, olano=8.5, sas=7.8, hlas=6.9, kdh=6.4, dem=5.3,
                sns=4.6, ali=4.4, sr=3.5)),
 # AKO júl 2026 — tlačová správa agentúry (zber 8.–14. 7., pre JOJ 24), 65,3 % rozhodnutých
 # v oth: Právo na pravdu 2,8 · Strana vidieka 0,3 · KSS 0,2 · Spravodlivosť 0,1
 dict(agency="AKO", d1=D("2026-07-08"), d2=D("2026-07-14"), sample="1,000", typ="poll",
      vals=dict(ps=20.8, smer=17.3, rep=9.7, sas=8.8, hlas=8.5, olano=8.0, kdh=7.7, dem=5.8,
                sns=4.8, ali=2.8, sr=2.2, lsns=0.2)),
 # Infostat júl 2026 — PDF tlačová správa CSV pri Infostate (zber 13.–17. 7. 2026, CAPI,
 # n = 1 049). V datasete predtým chýbal. Tabuľka uvádza len strany nad 1 %, preto súčet
 # 98,7 % a zvyšok ide do `oth` (Právo na pravdu 1,5 sa vyčleňuje cez PRAVDA).
 dict(agency="Infostat", d1=D("2026-07-13"), d2=D("2026-07-17"), sample="1,049", typ="poll",
      vals=dict(ps=19.2, smer=18.8, hlas=8.5, olano=8.5, sas=8.2, kdh=8.0, dem=7.0, rep=6.7,
                ali=5.4, sns=3.8, sr=3.1)),
 dict(agency="NMS", d1=D("2026-07-01"), d2=D("2026-07-06"), sample="1,002", typ="poll",
      vals=dict(ps=18.8, smer=15.4, rep=12.8, olano=9.1, sas=8.0, hlas=7.7, kdh=5.8, dem=5.1,
                ali=4.2, sr=3.5, sns=2.7, oth=2.3)),
 # NMS august 2026 — primárny článok NMS (zber 5.-10. 8. 2026, n = 1 001, bez zadávateľa).
 # Medzimesačné zmeny uvádzané v článku sedia s júlovým riadkom NMS v datasete
 # (Hlas -1,9 a Sme rodina +0,1 sedia na 0,1 p.b. kvôli zaokrúhľovaniu).
 # Právo na pravdu 3,6 sa vyčleňuje cez PRAVDA; zvyšok do 100 % ide do `oth`.
 dict(agency="NMS", d1=D("2026-08-05"), d2=D("2026-08-10"), sample="1,001", typ="poll",
      vals=dict(ps=19.2, smer=16.5, rep=13.3, olano=8.9, sas=7.4, hlas=5.9, kdh=5.9, dem=4.6,
                ali=4.0, sr=3.7, sns=2.9, zl=2.2)),
 # Infostat / CSV pri ŠÚ SR — august 2026, PDF tlačová správa (zber 3.–7. 8. 2026, CAPI, n = 1 046).
 # PDF uvádza len strany nad 1 %, súčet 99,1 %. Deklarovaná účasť 65,2 % (31,1 určite + 34,1 pravdepodobne).
 # Právo na pravdu 1,9 sa vyčleňuje cez PRAVDA.
 dict(agency="Infostat", d1=D("2026-08-03"), d2=D("2026-08-07"), sample="1,046", typ="poll",
      vals=dict(smer=20.4, ps=18.6, sas=9.8, hlas=8.9, rep=8.1, kdh=7.9, olano=6.6, dem=6.0,
                ali=5.8, sns=2.9, sr=2.2)),
 # Ipsos pre Denník N — august 2026, PDF tlačová správa z 25. 8. 2026 (zber 18.–23. 8. 2026, CAWI, n = 1 061).
 # Kontrola 2: májový aj júnový stĺpec v tabuľke tlačovej správy sedí s datasetom do desatiny.
 # Právo na Pravdu 3,1 ide cez PRAVDA. Tlačová správa uvádza „Iné strany 2,1"; dopočet zvyšku
 # do 100 % dáva 2,2 — rozdiel 0,1 p.b. je zaokrúhľovanie (stĺpec v PDF sčíta 99,9 %).
 dict(agency="Ipsos", d1=D("2026-08-18"), d2=D("2026-08-23"), sample="1,061", typ="poll",
      vals=dict(ps=18.1, smer=17.9, rep=10.9, olano=8.4, hlas=8.2, sas=8.2, kdh=7.3, dem=4.7,
                ali=3.4, sns=3.0, sr=2.8, zl=1.8)),
 # AKO august 2026 — PDF tlačová správa agentúry z 24. 8. 2026 (zber 6.–14. 8. 2026, CATI,
 # n = 1 000, exkluzívne pre JOJ 24). Rozhodnutých 68,6 %; nerozhodnutí 22,2, nešli by 5,8,
 # odmietli 3,4. Kontrola 2: júlový stĺpec v tabuľke PDF sedí s júlovým riadkom AKO v datasete
 # na desatinu pri všetkých stranách. Stĺpce PDF sčítajú presne 100,0 %.
 # Právo na pravdu 2,9 ide cez PRAVDA; v `oth` ostáva Pirátska strana 0,2 + Strana vidieka 0,2.
 dict(agency="AKO", d1=D("2026-08-06"), d2=D("2026-08-14"), sample="1,000", typ="poll",
      vals=dict(ps=21.0, smer=17.7, rep=9.8, sas=8.8, hlas=8.8, kdh=7.8, olano=7.7, sns=4.7,
                dem=4.3, ali=2.9, sr=2.7, ku=0.3, lsns=0.2)),
 # NMS september 2026 — primárny článok NMS z 10. 9. 2026 (zber 2.–7. 9. 2026, online
 # National Sample, n = 1 004, bez zadávateľa). Deklarovaná účasť 61 % (+1,3 p.b.) → TURNOUT_NMS.
 # Kontrola 2: všetky medzimesačné zmeny uvádzané v článku sedia s augustovým riadkom NMS
 # (PS 19,2+2,4; Smer 16,5-0,3; Rep 13,3+2,4; Hlas 5,9+0,5; Dem 4,6+0,1; SaS 7,4-0,7;
 # KDH a Slovensko „takmer totožné"), rozdiely max 0,1 p.b. zo zaokrúhľovania.
 # Právo na pravdu 2,1 ide cez PRAVDA. Článok menuje strany do 2 %; ostatné („menej ako
 # 2 percentá") nerozpisuje, preto ich skript dopočíta do `oth` (5,6). PolitPro k tomuto
 # prieskumu uvádza SNS 1,9 / ZĽ 1,6 / ĽSNS 1,0 / SV 0,5 / KÚ 0,5 — neoverené v primárnom
 # zdroji, preto nezapísané (viď QA_report.md).
 dict(agency="NMS", d1=D("2026-09-02"), d2=D("2026-09-07"), sample="1,004", typ="poll",
      vals=dict(ps=21.6, smer=16.2, rep=15.6, olano=9.0, sas=6.8, hlas=6.4, kdh=5.8,
                dem=4.8, ali=3.1, sr=3.0)),
 # Focus september 2026 — PDF tlačová správa agentúry z 10. 9. 2026 (zber 1.–7. 9. 2026,
 # osobné + online rozhovory, n = 1 012, pre portál 360tka.sk).
 # Kontrola 2: PDF má vedľa seba stĺpec jún 2026, ktorý sedí s júnovým riadkom Focusu
 # v datasete na desatinu pri všetkých stranách (PS 18,1 / Smer 17,7 / Rep 11,6 / Slovensko
 # 9,0 / Hlas 8,0 / SaS 7,0 / KDH 6,7 / Dem 4,8). Focus júl ani august 2026 nevydal.
 # Právo na pravdu 2,8 ide cez PRAVDA; v `oth` ostáva Strana vidieka 0,6 + iná strana 0,4.
 # Stĺpec PDF sčíta presne 100,0 %.
 # Rozpad účasti (10,9 % by nešlo voliť, 14,7 % „neviem", 74,4 % rozhodnutých) sa nezapisuje —
 # skript nemá pre Focus turnout tabuľku; zaznamenané v QA_report.md.
 dict(agency="Focus", d1=D("2026-09-01"), d2=D("2026-09-07"), sample="1,012", typ="poll",
      vals=dict(ps=17.3, smer=17.3, rep=12.4, olano=8.9, hlas=8.4, sas=7.5, kdh=6.4,
                dem=5.0, sns=4.0, ali=3.8, sr=3.2, zl=1.6, ku=0.4)),
 # Infostat / CSV pri ŠÚ SR — september 2026, PDF tlačová správa (zber 31. 8. – 4. 9. 2026,
 # CAPI, n = 1 095). PDF uvádza len strany nad 1 %, stĺpec sčíta 99,6 %.
 # Deklarovaná účasť 66,4 % (31,8 určite + 34,6 pravdepodobne) → TURNOUT_INFOSTAT.
 # Kontrola 2: PDF neuvádza medzimesačné zmeny ani porovnávací stĺpec, takže sa nedá
 # spraviť; smer zmien proti augustovému riadku Infostatu (Smer -1,7, Hlas -1,5,
 # Republika +1,8, Právo na pravdu +1,6) je konzistentný s Focusom aj NMS za september.
 # Právo na pravdu 3,5 ide cez PRAVDA; do `oth` ostáva 0,4 dopočtu.
 dict(agency="Infostat", d1=D("2026-08-31"), d2=D("2026-09-04"), sample="1,095", typ="poll",
      vals=dict(smer=18.7, ps=18.2, rep=9.9, kdh=8.8, sas=8.4, hlas=7.4, olano=6.9,
                dem=5.9, ali=5.0, sns=3.2, sr=2.2, lsns=1.5)),
 # SANEP september 2026 — prieskum pre ta3 (zber 11.–21. 9. 2026, n = 2 100, 18+,
 # stat. odchylka +/- 1,5 %). Zdroje: ta3.com (clanok 1072945) a spravy.stvr.sk z 24. 9. 2026 —
 # obe uvadzaju rovnake cisla pri vsetkych 11 stranach. Stlpec scita 97,2 %, oth = 2,8 dopoctom.
 # Kontrola 2: proti augustovemu riadku SANEP (12.-18. 8.) Smer +0,6, PS +0,1, Republika +0,7,
 # Demokrati -0,7 (pod 5 %) — zodpoveda titulkom "Smer zvysil naskok pred PS" a
 # "Demokrati mimo parlamentu". SANEP Pravo na pravdu samostatne nezverejnuje.
 dict(agency="SANEP", d1=D("2026-09-11"), d2=D("2026-09-21"), sample="2,100", typ="poll",
      vals=dict(smer=19.8, ps=18.6, rep=12.9, olano=8.7, sas=7.6, hlas=7.2, kdh=6.2,
                dem=4.6, sns=4.1, ali=4.1, sr=3.4)),
 # Ipsos september 2026 — PDF tlacova sprava Ipsos pre Dennik N z 24. 9. 2026
 # (zber 18.-22. 9. 2026, online, n = 1 030, 18+). PDF uvadza strany nad 1 %,
 # stlpec scita 100,1 % (zaokruhlovanie). Pravo na pravdu 2,2 ide cez PRAVDA.
 # Ipsos uvadza aj "Volebna ucast by bola 64 %" — nezapisane, skript nema pre Ipsos
 # turnout tabulku a isty bod by bol v krivke osamoteny; zaznamenane v QA_report.md.
 # Kontrola 2: proti augustovemu riadku Ipsosu PS 18,1->19,0 ("mierny narast"),
 # Smer 17,9->16,9 ("mierny pokles"), Republika 10,9->12,8 ("priblizila sa k 13 %"),
 # Slovensko 8,4->10,7 ("narast"), Hlas 8,2->6,6 ("pokles"), Demokrati 4,7->5,5
 # ("prekrocili hranicu zvolitelnosti"), SaS/KDH/Alianciu PDF oznacuje za stabilne —
 # vsetko sedi. Mandaty v sprave (PS 33, Smer 29, Rep 22, S 19, SaS 15, KDH 12,
 # Hlas 11, Dem 9) davaju spolu 150. POZOR: agregator PolitPro uvadza pri tomto
 # prieskume SaS 8,8 — tlacova sprava Ipsosu uvadza 8,4; zapisana je hodnota z PDF.
 dict(agency="Ipsos", d1=D("2026-09-18"), d2=D("2026-09-22"), sample="1,030", typ="poll",
      vals=dict(ps=19.0, smer=16.9, rep=12.8, olano=10.7, sas=8.4, kdh=7.0, hlas=6.6,
                dem=5.5, ali=3.9, sns=2.2, sr=2.0)),
 # AKO september 2026 — PDF tlacova sprava AKO pre JOJ 24 (publikovana 1. 10. 2026,
 # zber 10.-21. 9. 2026, n = 2 000, 50 % telefonicky + 50 % online).
 # Rozpad: rozhodnutych 73 %, nevedelo sa rozhodnut 14,6 %, neslo by volit 11,1 %,
 # odmietlo odpovedat 1,3 % (suci 100,0 %) -> TURNOUT_AKO.
 # Pravo na pravdu 2,7 ide cez PRAVDA. Menovane strany scitaju 95,8 %; PDF uvadza
 # "Ostatne strany 4,2 %" bez rozpisu, co presne zodpoveda dopoctu `oth`.
 # Kontrola 2: augustovy stlpec PDF (PS 21,0 · Smer 17,7 · Rep 9,8 · Hlas 8,8 ·
 # SaS 8,8 · KDH 7,8 · Slovensko 7,7 · SNS 4,7 · Dem 4,3 · Ali 2,9 · SR 2,7 ·
 # Pravda 2,9 · ostatne 0,9) sedi bod po bode s riadkom AKO 2026-08-14 v datasete.
 dict(agency="AKO", d1=D("2026-09-10"), d2=D("2026-09-21"), sample="2,000", typ="poll",
      vals=dict(ps=18.9, smer=17.1, rep=9.7, hlas=8.6, olano=8.1, sas=8.1, kdh=6.9,
                sns=4.8, dem=4.4, ali=3.3, sr=3.2)),
 # NMS oktober 2026 — primarny clanok NMS "Volebny model oktober 2026" (publ. 7. 10. 2026),
 # zber 1.-5. 10. 2026, online, n = 1 005, 18+. Clanok uvadza strany nad 2 %, o ostatnych
 # pise "Ostatne subjekty ziskali menej ako 2 percenta" (bez rozpisu) -> zapisane su len
 # menovane strany, `oth` dopocita skript ako zvysok do 100 (menovane scitaju 94,2 %).
 # Rovnako ako pri NMS 2026-09-07 teda SNS/ZL/KU/LSNS nemaju vlastnu hodnotu; sekundarne
 # zdroje (Wikipedia, PolitPro) pre ne uvadzaju SNS 1,5 · ZL 1,9 · LSNS 0,9 · KU 0,6 ·
 # SV 0,5 — nezapisane, nejde o primarny zdroj (pozri QA_report.md).
 # Pravo na pravdu 2,3 ide cez PRAVDA, deklarovana ucast 58,7 cez TURNOUT_NMS.
 # Kontrola 2: vsetky medzimesacne zmeny z clanku sedia s riadkom NMS 2026-09-07
 # (PS 21,6 -2,1 -> 19,5 · Smer 16,2 +1,6 -> 17,8 · Republika 15,6 -1,4 -> 14,2 ·
 # Slovensko 9,0 bez zmeny · KDH 5,8 +0,4 -> 6,2 · Hlas 6,4 -0,5 -> 5,9 ·
 # Demokrati 4,8 +0,1 -> 4,9 · Sme rodina 3,0 +0,1 -> 3,1 · Pravda 2,1 +0,2 -> 2,3).
 # Dve zaokruhlovacie odchylky: SaS clanok uvadza "rovnych 8 %" a zaroven "+1,3 p.b."
 # (6,8+1,3 = 8,1) a Maďarska aliancia "3,3" pri "+0,1" (3,1+0,1 = 3,2) — zapisane su
 # absolutne hodnoty z clanku. Mandaty v clanku (PS 36 · Smer 33 · Rep 27 · S 17 ·
 # SaS 15 · Hlas 11 · KDH 11) davaju spolu 150.
 dict(agency="NMS", d1=D("2026-10-01"), d2=D("2026-10-05"), sample="1,005", typ="poll",
      vals=dict(ps=19.5, smer=17.8, rep=14.2, olano=9.0, sas=8.0, kdh=6.2, hlas=5.9,
                dem=4.9, ali=3.3, sr=3.1)),
 # Infostat oktober 2026 — PDF tlacova sprava CSV pri Infostate
 # (Volebne_preferencie_oktober_2026.pdf), zber 5.-9. 10. 2026, n = 1 080.
 # PDF uvadza len strany nad 1 % (najnizsia SNS 1,7), takze stlpec scita 99,0 %
 # a `oth` sa dopocita na 1,0 (po odpocte Prava na pravdu 2,4 cez PRAVDA).
 # Deklarovana ucast 66,1 % (31,6 urcite + 34,5 pravdepodobne) -> TURNOUT_INFOSTAT.
 # Kontrola 1: menovane strany scitaju 99,0 % — v norme.
 # Kontrola 2: PDF medzimesacne zmeny neuvadza. Proti septembrovemu riadku Infostatu
 # Slovensko +2,6 · Republika +2,1 · Sme rodina +1,9 · SaS -2,1 · SNS -1,5 — smer zmien
 # sedi s titulkami SITA ("najviac si polepsili matovicovci, Republika a Sme rodina")
 # aj Refresher/ta3 ("SaS sa prepadla"). Cisla potvrdene nezavisle v ta3 (clanok 1077371).
 dict(agency="Infostat", d1=D("2026-10-05"), d2=D("2026-10-09"), sample="1,080", typ="poll",
      vals=dict(smer=19.0, ps=18.5, rep=12.0, olano=9.5, kdh=8.6, hlas=7.4, sas=6.3,
                dem=4.8, ali=4.7, sr=4.1, sns=1.7)),
 # Focus oktober 2026 — prieskum pre 360tka.sk, zber 12.-19. 10. 2026, n = 1 017
 # (osobne + online dotazniky). Zdroje: spravy.stvr.sk (20. 10. 2026) a Refresher
 # (clanok 213688) — obe uvadzaju rovnake hodnoty pri vsetkych 12 hlavnych stranach,
 # Refresher navyse Za ludi 1,1 a Stranu vidieka 1,0 (Strana vidieka nema vlastny stlpec,
 # ide do `oth` dopoctom). Menovane strany scitaju 95,7 %, oth = 4,3 - 2,7 (Pravo na
 # pravdu cez PRAVDA) = 1,6.
 # Kontrola 2: vsetkych 8 medzimesacnych zmien zo STVR sedi s riadkom Focus 2026-09-07
 # (PS 17,3 +0,1 · Smer 17,3 -0,3 · Republika 12,4 -1,1 · Slovensko 8,9 +0,8 ·
 # Hlas 8,4 +0,1 · KDH 6,4 bez zmeny · SaS 7,5 -1,2 · Demokrati 5,0 +0,8).
 # Focus uvadza aj rozpad: 13,7 % by neslo volit, 12,8 % neuviedlo preferenciu
 # (=> rozhodnutych 73,5 %) — nezapisane, skript nema pre Focus turnout tabulku
 # a isty bod by bol v krivke osamoteny; zaznamenane v QA_report.md.
 dict(agency="Focus", d1=D("2026-10-12"), d2=D("2026-10-19"), sample="1,017", typ="poll",
      vals=dict(ps=17.4, smer=17.0, rep=11.3, olano=9.7, hlas=8.5, kdh=6.4, sas=6.3,
                dem=5.8, ali=4.4, sr=4.3, sns=3.5, zl=1.1)),
 # Ipsos oktober 2026 — prieskum pre Dennik N, zber 15.-19. 10. 2026, online, n = 1 032,
 # 18+, vazene (pohlavie, vek, region, vzdelanie, narodnost, velkost obce, ekonomicka
 # aktivita, prijem). Volebny model: aktualna vlna + predosla s polovicnou vahou.
 # Zdroje: ipsos.com (stranka prieskumu) + plna tabulka v pravda.sk (clanok 2063383),
 # overene aj v spravy.stvr.sk a Refresheri (clanok 213765).
 # Kontrola 1: menovane strany + Pravo na pravdu scitaju 98,0 % (Pravda uvadza
 # "ostatne 2,2", t. j. 100,2 so zaokruhlenim) — v norme.
 # Krizova kontrola mandatov z Ipsosu (PS 33 · Smer 32 · Rep 19 · Slovensko 18 · SaS 14 ·
 # KDH 13 · Hlas 12 · Demokrati 9 = 150): pri sucte stran nad 5 % = 85,1 davaju vsetkych
 # 8 hodnot presne tieto mandaty, cim su potvrdene aj SaS 8,1 a KDH 7,3, ktore Ipsos
 # v texte neuvadza ciselne.
 # Ipsos uvadza "volebna ucast by bola 64 %" — nezapisane (rovnako ako 9/2026),
 # skript nema pre Ipsos turnout tabulku; zaznamenane v QA_report.md.
 dict(agency="Ipsos", d1=D("2026-10-15"), d2=D("2026-10-19"), sample="1,032", typ="poll",
      vals=dict(ps=18.6, smer=18.4, rep=10.8, olano=10.0, sas=8.1, kdh=7.3, hlas=6.6,
                dem=5.3, ali=3.4, sr=2.4, sns=2.0, zl=1.8)),

 # ---------------- SCIO (Agentura SCIO, Martin Klus) ----------------
 # Nova agentura v datasete (doplnena 22. 10. 2026). Vsetky hodnoty su odcitane priamo
 # z grafov v tlacovych spravach na agenturascio.sk ("Ak by sa parlamentne volby do NR SR
 # konali tuto sobotu..."), teda z primarneho zdroja. SCIO publikuje MODEL ROZHODNUTYCH
 # VOLICOV (rovnaka velicina ako AKO), hodnoty na dve desatiny a vratane malych stran.
 # Ucast ani rozpad nerozhodnutych SCIO nezverejnuje -> ziadna turnout tabulka.
 # Strana vidieka, Nova strana O. Luntera, Ludskost a prosperita, Domov-NS a Narodna
 # koalicia nemaju vlastny stlpec -> idu do `oth` (dopocet do 100). Pravo na pravdu ide
 # cez PRAVDA. Kontrola 1 pri kazdom riadku: graf scita 99,6-100,1 %.
 # NEZARADENE vlny (zdovodnenie v QA_report.md): 10/2024 (model s ponukou "ina strana /
 # hnutie" 15,8 % — ina metodika, skreslilo by trend), 6/2024 (clanok neobsahuje graf),
 # 8/2026 (clanok o hypotetickej konzervativnej koalicii, zber 8.-13. 7. = ta ista vlna
 # ako julovy model, nie samostatne meranie).

 dict(agency="SCIO", d1=D("2024-12-10"), d2=D("2024-12-16"), sample="1,000", typ="poll",
      vals=dict(ps=21.60, smer=21.40, rep=12.70, hlas=10.60, olano=7.20, kdh=6.50,
                dem=5.20, sas=4.80, sr=4.80, sns=3.20, ali=2.10)),  # scita 100,1 -> bez dopoctu oth
 dict(agency="SCIO", d1=D("2025-01-07"), d2=D("2025-01-13"), sample="1,000", typ="poll",
      vals=dict(ps=23.0, smer=20.9, rep=10.4, hlas=10.2, olano=8.6, kdh=6.0, sas=5.5,
                dem=5.3, sr=4.8, sns=2.9, ali=2.4)),  # graf 1/2025 na jedno desatinne miesto, scita 100,0
 dict(agency="SCIO", d1=D("2025-04-28"), d2=D("2025-05-02"), sample="1,000", typ="poll",
      vals=dict(ps=21.15, smer=20.35, rep=10.31, hlas=9.37, olano=8.17, kdh=6.96,
                sas=6.02, sns=4.95, dem=4.69, sr=4.42, ali=3.62)),  # prieskum pre Startitup, scita 100,0
 dict(agency="SCIO", d1=D("2025-06-24"), d2=D("2025-06-30"), sample="1,000", typ="poll",
      vals=dict(smer=21.09, ps=20.83, rep=11.62, olano=8.94, hlas=8.54, kdh=6.54,
                sas=5.87, dem=4.81, sr=4.41, sns=3.60, ali=1.74, zl=1.60)),  # Narodna koalicia 0,40 -> oth
 dict(agency="SCIO", d1=D("2025-09-17"), d2=D("2025-09-22"), sample="1,000", typ="poll",
      vals=dict(ps=20.37, smer=16.46, rep=10.61, olano=8.78, hlas=8.05, sas=6.46,
                kdh=5.98, dem=5.12, sns=4.15, sr=3.90, ali=3.17, zl=1.83, ku=1.22)),
 dict(agency="SCIO", d1=D("2025-10-10"), d2=D("2025-10-16"), sample="1,000", typ="poll",
      vals=dict(ps=20.87, smer=16.16, rep=11.58, olano=8.78, hlas=7.51, sas=7.25,
                dem=5.34, kdh=5.22, sr=4.20, sns=3.94, ali=2.93, zl=1.65, ku=0.89)),
 dict(agency="SCIO", d1=D("2025-11-10"), d2=D("2025-11-14"), sample="1,000", typ="poll",
      vals=dict(ps=22.33, smer=17.00, rep=11.79, olano=8.19, hlas=8.06, sas=7.07,
                kdh=5.33, dem=5.09, sns=3.97, sr=3.85, ali=2.98, zl=1.49)),
 dict(agency="SCIO", d1=D("2025-12-09"), d2=D("2025-12-17"), sample="1,000", typ="poll",
      vals=dict(ps=22.04, smer=16.31, rep=12.63, olano=8.97, sas=7.10, hlas=7.10,
                dem=5.98, kdh=5.40, sr=4.61, sns=3.86, ali=3.11)),  # Domov-NS 0,87 -> oth
 dict(agency="SCIO", d1=D("2026-01-20"), d2=D("2026-01-27"), sample="4,000", typ="poll",
      vals=dict(ps=22.16, smer=15.50, rep=11.67, olano=7.82, sas=7.51, hlas=7.19,
                kdh=5.76, dem=5.74, sr=3.82, ali=3.58, sns=3.37, zl=2.16, ku=0.86)),
 dict(agency="SCIO", d1=D("2026-02-20"), d2=D("2026-02-24"), sample="1,000", typ="poll",
      vals=dict(ps=17.98, smer=16.62, rep=11.85, olano=9.54, sas=6.68, hlas=6.54,
                dem=6.13, kdh=5.72, ali=3.95, sns=3.95, sr=3.54, zl=2.18, ku=1.09)),
 dict(agency="SCIO", d1=D("2026-03-27"), d2=D("2026-03-31"), sample="1,025", typ="poll",
      vals=dict(ps=18.51, smer=17.56, rep=11.39, olano=9.96, sas=7.35, hlas=7.12,
                kdh=6.05, dem=5.56, sr=4.03, ali=3.56, sns=3.20, zl=1.78, ku=0.59)),
 dict(agency="SCIO", d1=D("2026-05-07"), d2=D("2026-05-11"), sample="1,031", typ="poll",
      vals=dict(ps=19.70, smer=15.41, rep=11.47, olano=9.62, sas=7.42, hlas=6.60,
                kdh=6.37, dem=5.21, sr=4.06, sns=3.94, ali=3.13, zl=1.51, ku=0.70)),
 dict(agency="SCIO", d1=D("2026-06-01"), d2=D("2026-06-04"), sample="1,023", typ="poll",
      vals=dict(ps=18.58, smer=17.03, rep=10.97, olano=9.55, hlas=8.00, sas=7.48,
                kdh=6.19, dem=6.06, sr=3.87, ali=3.61, sns=3.48, zl=1.55, ku=0.52,
                lsns=0.52)),
 dict(agency="SCIO", d1=D("2026-07-08"), d2=D("2026-07-13"), sample="1,028", typ="poll",
      vals=dict(ps=17.18, smer=16.41, rep=10.08, olano=9.04, hlas=8.91, sas=8.14,
                kdh=5.68, dem=5.68, sr=4.01, sns=3.49, ali=3.36, zl=2.33, ku=0.78,
                lsns=0.52)),
 dict(agency="SCIO", d1=D("2026-08-28"), d2=D("2026-09-03"), sample="1,020", typ="poll",
      vals=dict(smer=17.32, ps=16.94, rep=10.45, olano=9.30, hlas=9.04, sas=8.41,
                kdh=5.61, dem=5.22, sns=3.69, sr=3.57, ali=3.57, zl=1.27, ku=0.64)),
 # SCIO 10/2026 — pre portal TEMA.21; cisla z grafu SCIO sa zhoduju s plnou tabulkou
 # v clanku tema21.sk (dva nezavisle zdroje, vsetkych 18 hodnot do stotiny).
 dict(agency="SCIO", d1=D("2026-09-24"), d2=D("2026-09-30"), sample="1,025", typ="poll",
      vals=dict(ps=17.03, smer=15.46, rep=11.59, olano=10.02, hlas=8.70, sas=7.85,
                dem=5.68, kdh=5.43, sr=3.62, ali=3.50, sns=2.42, zl=1.45, lsns=0.97,
                ku=0.48)),

 # AKO 10/2026 — primarny zdroj: tlacova sprava ag.AKO (PDF)
 # ako.sk/wp-content/uploads/2026/10/ag.AKO_VOLEBNE-PREF-OKTOBER-2026-tlacova-sprava.pdf
 # Zber 21.-28. 10. 2026, telefonicky prieskum, n = 1 000. Pre JOJ 24.
 # Menovane strany scitaju 96,7 %; + Pravo na pravdu 2,9 (cez PRAVDA) = 99,6;
 # + Strana vidieka 0,4 (bez vlastneho stlpca) = 100,0 -> `oth` sa dopocita na 0,4,
 # co presne zodpoveda Strane vidieka. PDF v oktobri riadok "Ostatne strany" neuvadza.
 # Kontrola 2: septembrovy stlpec PDF (PS 18,9 · Smer 17,1 · Rep 9,7 · Hlas 8,6 ·
 # Slovensko 8,1 · SaS 8,1 · KDH 6,9 · SNS 4,8 · Dem 4,4 · Ali 3,3 · SR 3,2 ·
 # Pravda 2,7) sedi bod po bode s riadkom AKO 2026-09-21 v datasete.
 # Krizova kontrola PolitPro: AKO 28. 10. 2026 — PS 19,1 · Smer 16,6 · Rep 10,4 ·
 # Slovensko 9,9 · SaS 8,6 · Hlas 8,2 · KDH 7,3 · Dem 5,1 — zhodne.
 # Rozpad rozhodnutosti ide cez TURNOUT_AKO (rozhodnuti 66,8 %).
 dict(agency="AKO", d1=D("2026-10-21"), d2=D("2026-10-28"), sample="1,000", typ="poll",
      vals=dict(ps=19.1, smer=16.6, rep=10.4, olano=9.9, sas=8.6, hlas=8.2, kdh=7.3,
                dem=5.1, sns=4.5, ali=4.4, sr=2.1, lsns=0.5)),
 # SANEP 10/2026 — exkluzivne pre ta3, clanok 29. 10. 2026
 # ta3.com/politika/clanok/1079689/... ; zber 12.-26. 10. 2026, CAWI, n = 2 300, 18+,
 # chyba +-1,5 b. Model z 69,6 % rozhodnutych (nerozhodnutych 12,3 %, nesli by 18,1 %).
 # Clanok vymenuva len strany nad 1 %. Menovane scitaju 94,4 %; + Pravo na pravdu 1,6
 # (cez PRAVDA) = 96,0; + Strana vidieka 1,1 = 97,1 -> `oth` sa dopocita na 4,0.
 # Pravo na pravdu: ta3 (primarny) aj pravda.sk uvadzaju 1,6; spravy.stvr.sk uvadza 1,9
 # — berie sa 1,6 (dva zdroje vratane primarneho), rozpor zapisany v QA_report.md.
 # Kontrola 2: vsetky styri zmeny uvedene v clanku sedia s riadkom SANEP 2026-09-21 —
 # Smer 19,8->18,9 (-0,9), PS 18,6->18,4 (-0,2), Rep 12,9->12,1 (-0,8),
 # SNS 4,1->2,9 (-1,2).
 dict(agency="SANEP", d1=D("2026-10-12"), d2=D("2026-10-26"), sample="2,300", typ="poll",
      vals=dict(smer=18.9, ps=18.4, rep=12.1, olano=8.9, sas=7.7, hlas=6.9, kdh=6.4,
                dem=4.8, ali=3.9, sr=3.5, sns=2.9)),
 # NMS november 2026 — primarny zdroj nms.global/sk/volebny-model-november-2026/ (11. 11. 2026),
 # text clanku cital priamo prehliadac. Zber 5.-8. 11. 2026, online dopytovanie, n = 1 004,
 # bez zadavatela. Clanok cislami vymenuva 11 stran, ostatne zhrnie ako "menej ako 2 percenta";
 # SNS 1,9 a Za ludi 1,9 su odcitane z primarneho grafu NMS (Flourish 30851791, pole
 # _Flourish_data), ktoreho hodnoty pre vsetkych 11 menovanych stran sedia s textom presne.
 # Pravo na pravdu 3,0 ide cez PRAVDA, deklarovana ucast 59,8 cez TURNOUT_NMS.
 # Kontrola 1: menovane strany + SNS + Za ludi + Pravda scitaju 97,3 % -> `oth` 2,7.
 # Kontrola 2: vsetky medzimesacne zmeny z clanku sedia s riadkom NMS 2026-10-05
 # (PS 19,5 -0,3 -> 19,2 · Smer 17,8 +0,1 -> 17,9 · Republika 14,2 -1,2 -> 13,0 ·
 # Hlas 5,9 +1,5 -> 7,4 · Demokrati 4,9 bez zmeny · Pravda 2,3 +0,7 -> 3,0 ·
 # Sme rodina 3,1 -0,8 -> 2,3 · ucast 58,7 +1,1 -> 59,8). Styri zaokruhlovacie odchylky
 # po 0,1 p.b.: Slovensko (9,0 +0,9 = 9,9 vs uvedene 9,8), SaS (8,0 -0,2 = 7,8 vs 7,9),
 # KDH (6,2 -1,1 = 5,1 vs 5,0), Ali (3,3 -0,1 = 3,2 vs 3,1) — zapisane su absolutne
 # hodnoty z clanku. Mandaty v clanku (PS 36 · Smer 34 · Rep 24 · S 18 · SaS 15 ·
 # Hlas 14 · KDH 9) davaju spolu 150.
 dict(agency="NMS", d1=D("2026-11-05"), d2=D("2026-11-08"), sample="1,004", typ="poll",
      vals=dict(ps=19.2, smer=17.9, rep=13.0, olano=9.8, sas=7.9, hlas=7.4, kdh=5.0,
                dem=4.9, ali=3.1, sr=2.3, sns=1.9, zl=1.9)),
 # Infostat / CSV november 2026 — primarny zdroj PDF
 # infostat.sk/csv/suhrnna-sprava/pdf/Volebne_preferencie_november_2026.pdf
 # Zber 2.-6. 11. 2026, technika CAPI, n = 1 001, kvoty pohlavie/vek/vzdelanie/
 # narodnost/region/velkost sidla. Tabulka uvadza len strany nad 1 %.
 # Nezavisle potvrdene dvoma dalsimi zdrojmi, ktore uvadzaju vsetkych 12 hodnot
 # do desatiny zhodne: info.sk/TASR (clanok 283842, 16. 11. 2026) a spravy.stvr.sk
 # (16. 11. 2026, "Aj statny prieskum potvrdil vyrovnany suboj na cele").
 # Kontrola 1: 12 menovanych stran scita 98,6 % — v norme. Bez Prava na pravdu
 # (ide cez PRAVDA) scitaju vals 96,4 %, `oth` sa dopocita na 1,4.
 # Kontrola 2: vsetky styri medzimesacne porovnania z clanku STVR sedia s riadkom
 # Infostat 2026-10-09 v datasete — Republika 12,0 -> 9,7 (clanok: "v oktobrovom
 # prieskume skoncila s dvanastimi percentami"), Hlas 7,4 -> 9,5, Demokrati
 # 4,8 -> 7,1, SNS 1,7 -> 2,0. Zhoda bod po bode.
 # Deklarovana ucast 68,8 % (33,3 urcite + 35,5 pravdepodobne) -> TURNOUT_INFOSTAT.
 dict(agency="Infostat", d1=D("2026-11-02"), d2=D("2026-11-06"), sample="1,001", typ="poll",
      vals=dict(ps=17.6, smer=17.4, rep=9.7, hlas=9.5, olano=8.9, sas=8.6, kdh=8.1,
                dem=7.1, ali=4.6, sr=2.9, sns=2.0)),
 # Ipsos pre Dennik N, november 2026 — PRVA VLNA S MERANOU KOALICIOU PS + DEMOKRATI.
 # Primarny zdroj: tlacova sprava Ipsosu z 22. 11. 2026 (PDF na ipsos.com), zber
 # 16.-20. 11. 2026, online, n = 1 009. Ipsos po oznameni dohody zaradil do merania
 # koaliciu ako JEDEN subjekt (24,1 %) a pri PS aj Demokratoch ma v novembrovom
 # stlpci pomlcku — samostatne hodnoty teda neexistuju a nedaju sa odvodit.
 # Preto ide hodnota do kluca `psdem` a `ps`/`dem` zostavaju prazdne.
 # Kontrola 1: menovane subjekty (vratane koalicie a Prava na pravdu 2,4 cez PRAVDA)
 # scitaju 97,8 %, `oth` sa dopocita na 2,2 — sedi s polozkou "Ine strany 2,2 %"
 # v tabulke Ipsosu.
 # Kontrola 2: oktobrovy stlpec tej istej tabulky sedi s riadkom Ipsos 2026-10-19
 # bod po bode pri vsetkych 13 hodnotach (vratane SaS 8,1 a KDH 7,3, ktore boli
 # v oktobri doplnene krizovou kontrolou mandatov — tym sa spatne potvrdili).
 # Mandaty v sprave: koalicia 42 · Smer 30 · Republika 21 · Slovensko 19 · SaS 14 ·
 # KDH 12 · Hlas 12 = 150. Ucast 63 % — nezapisana (nie je tabulka TURNOUT_IPSOS).
 dict(agency="Ipsos", d1=D("2026-11-16"), d2=D("2026-11-20"), sample="1,009", typ="poll",
      vals=dict(psdem=24.1, smer=17.2, rep=12.3, olano=10.8, sas=8.5, kdh=6.9,
                hlas=6.8, ali=4.3, sr=2.0, zl=1.4, sns=1.0)),
 # SANEP 11/2026 — exkluzivne pre ta3, clanok pravda.sk 2084411 (24. 11. 2026).
 # Zber 16.-20. 11. 2026, CAWI, n = 2 100, 18+, chyba +-1,5 b. Model z 70,8 %
 # rozhodnutych (nerozhodnutych 11,7 %, nesli by 17,5 %) — rozpad sa NEZAPISUJE,
 # tabulka TURNOUT_SANEP neexistuje (otvorena vec pre Jana, viz QA_report.md).
 # SANEP meral PS a Demokratov ESTE SAMOSTATNE — clanok vyslovne uvadza, ze prieskum
 # "nezohladnuje dohodu o vytvoreni koalicie PS a Demokratov". Preto ps=18,1 a dem=4,9
 # a `psdem` sa dopocita (psdem_merane = 0).
 # Kontrola 1: menovane strany + Pravo na pravdu 1,9 (cez PRAVDA) scitaju 95,9 %,
 # `oth` sa dopocita na 4,1 — presne polozka "ostatne politicke subjekty 4,1 %".
 # Kontrola 2: vsetky tri zmeny uvedene v clanku sedia s riadkom SANEP 2026-10-26 —
 # Smer 18,9 -> 18,3 (-0,6), PS 18,4 -> 18,1 (-0,3), Republika 12,1 -> 11,9 (-0,2).
 # Krizova kontrola mandatov: strany nad 5 % scitaju 78,4; najvacsie zvysky davaju
 # Smer 35 · PS 35 · Republika 23 · Slovensko 17 · SaS 14 · Hlas 14 · KDH 12 = 150,
 # co je presne rozdelenie uvedene v clanku.
 dict(agency="SANEP", d1=D("2026-11-16"), d2=D("2026-11-20"), sample="2,100", typ="poll",
      vals=dict(smer=18.3, ps=18.1, rep=11.9, olano=9.1, sas=7.6, hlas=7.3, kdh=6.1,
                dem=4.9, ali=3.7, sr=3.2, sns=2.8, ku=1.0)),
 # Focus pre 360tka.sk, november 2026 — DRUHA VLNA S MERANOU KOALICIOU PS + DEMOKRATI
 # (po Ipsose 11/2026). Zber 16.-24. 11. 2026, osobne + online rozhovory, n = 1 013.
 # Zdroj cisel: plnotextovy clanok topky.sk 9563843 (25. 11. 2026, 18:37), ktory uvadza
 # kompletny zoznam stran, datumy zberu, vzorku aj prepocet mandatov od agentury.
 # Primarny zadavatel 360tka.sk vysiela k vlne video "Volby by jasne vyhrala koalicia
 # PS+Demokrati" (25. 11. 2026) s udajom "s Matovicovcami ma opozicia 82 kresiel".
 # Focus zaradil koaliciu ako JEDEN subjekt (22,2 %) -> hodnota ide do `psdem`,
 # `ps`/`dem` zostavaju prazdne (psdem_merane = 1).
 # Kontrola 1: menovane subjekty + Pravo na pravdu 3,1 (cez PRAVDA) scitaju 97,7 %,
 # `oth` sa dopocita na 2,3.
 # Kontrola 2: clanok uvadza oktobrove porovnanie PS 17,4 + Demokrati 5,8 = 23,2 —
 # sedi na desatinu s riadkom Focus 2026-10-19 v datasete (vratane dopocitaneho psdem).
 # Krizova kontrola mandatov: strany nad kvorom scitaju 82,6 (koalicia ma kvorum 7 %);
 # najvacsie zvysky davaju koalicia 40 · Smer 32 · Republika 20 · Slovensko 19 ·
 # Hlas 16 · SaS 12 · KDH 11 = 150 — presne cisla z clanku. Sucet opozicnych kresiel
 # 40 + 12 + 11 + 19 = 82 nezavisle potvrdzuje video 360tky.
 # Rozpad rozhodnutosti (nesli by 10,9 %, nevedeli 14,5 %) ide cez TURNOUT_FOCUS;
 # agentura upozornuje, ze 74,6 % rozhodnutych nie je odhad volebnej ucasti.
 dict(agency="Focus", d1=D("2026-11-16"), d2=D("2026-11-24"), sample="1,013", typ="poll",
      vals=dict(psdem=22.2, smer=17.3, rep=11.2, olano=10.4, hlas=8.8, sas=6.6,
                kdh=6.1, ali=4.4, sns=3.3, sr=2.9, zl=1.4)),
 # SCIO november 2026 — primarny zdroj agenturascio.sk, clanok "Novy prieskum SCIO:
 # PS s Demokratmi by vyhrali volby..." (publ. 27. 11. 2026). Zber 19.-24. 11. 2026,
 # n = 1 036, model rozhodnutych volicov. Tato vlna ma cisla VYNIMOCNE aj v texte
 # clanku, nielen v grafe — obe sa citali a su zhodne; graf
 # agenturascio.sk/wp-content/uploads/2026/11/image0-3.jpeg (patricka "Zber dat
 # prebiehal 19. - 24. novembra 2026", "Model rozhodnutych volicov, vzorka 1 036
 # respondentov") odcitany v prehliadaci. Nezavisle potvrdene aj clankom topky.sk
 # 9565607 (27. 11. 2026) — vsetkych 16 hodnot do stotiny rovnakych.
 # PRVA vlna SCIO, ktora meria koaliciu PS + Demokrati ako JEDEN subjekt (21,25)
 # -> ide do `psdem`, `ps` a `dem` zostavaju prazdne. Druha agentura po Ipsose.
 # Prvykrat sa meria aj Taraba — Rozvoj Slovenska (2,56).
 # Kontrola 1: 16 poloziek grafu scita presne 100,00 %. Bez Prava na pravdu (3,05,
 # ide cez PRAVDA) a bez troch stran bez vlastneho stlpca — Taraba 2,56,
 # Strana vidieka 1,34, Pcolinsky – Bratia Slovenska 1,10 — scitaju vals 91,95 %,
 # takze `oth` sa dopocita presne na 5,00.
 # Kontrola 2 — krizova kontrola mandatov: strany nad kvorom (koalicia 7 %, ostatne
 # 5 %) scitaju 81,33. Mandaty z grafu aj textu clanku: koalicia 39 · Smer 30 ·
 # Republika 21 · Slovensko 19 · Hlas 15 · SaS 15 · KDH 11 = 150. Blokove sucty
 # z clanku sedia presne: PS+Dem+SaS+KDH = 65, Smer+Hlas+Republika = 66.
 # (Vlastny prepocet najvacsimi zvyskami da Slovensko 18 / KDH 12 — zvysky 0,68 vs
 # 0,71 su od seba 0,03, takze poradie sa prehodi uz pri nezaokruhlenych vstupoch;
 # suhrn 150 aj oba blokove sucty sedia, kontrola teda presla.)
 # Medzivlnove zmeny clanok cislami neuvadza, len slovne — vsetky styri sedia
 # proti riadku SCIO 2026-09-30 v datasete: koalicia je nizsia nez sucet vtedajsich
 # samostatnych preferencii (PS 17,03 + Dem 5,68 = 22,71 vs 21,25 teraz);
 # SaS si polepsila (7,85 -> 8,06) a KDH tiez (5,43 -> 6,35); Republika
 # (11,59 -> 11,36) a Slovensko (10,02 -> 10,13) drzia dvojciferny vysledok.
 dict(agency="SCIO", d1=D("2026-11-19"), d2=D("2026-11-24"), sample="1,036", typ="poll",
      vals=dict(psdem=21.25, smer=16.12, rep=11.36, olano=10.13, hlas=8.06,
                sas=8.06, kdh=6.35, sr=3.17, ali=3.05, sns=2.08, zl=1.22, ku=1.10)),
 # AKO november 2026 — primarny zdroj PDF tlacovej spravy
 # ako.sk/wp-content/uploads/2026/12/ag.AKO_VOLEBNE-PREF-NOVEMBER-2026-tlacova-sprava-final.pdf
 # POZOR na cestu: PDF je nahrate v priecinku /2026/12/, nie /2026/11/ (vyslo 1. 12.).
 # Zber 18.-28. 11. 2026, telefonicky (CATI), n = 1 000, exkluzivne pre JOJ 24.
 # Vlna vysla az 1. 12., teda s mesiacnym meskanim oproti zvyku — dva behy ju hladali
 # marne, lebo na titulke ako.sk este nebola.
 # TRETIA agentura (po Ipsose a SCIO), ktora meria koaliciu PS + Demokrati ako JEDEN
 # subjekt — 24,2 ide do `psdem`, `ps` a `dem` zostavaju prazdne. V oktobrovom stlpci
 # PDF su PS (19,1) a Demokrati (5,1) este zvlast.
 # Kontrola 1: 14 poloziek tabulky scita presne 100,0 %. Bez Prava na pravdu (2,0, ide
 # cez PRAVDA) a bez dvoch poloziek bez vlastneho stlpca — Bratia Slovenska 0,3
 # a "Ostatne strany" 0,9 — scitaju vals 96,8 % -> `oth` sa dopocita presne na 1,2.
 # Kontrola 2: PDF ma porovnavaci stlpec OKTOBER 2026 a sedi s riadkom AKO 2026-10-28
 # v datasete VO VSETKYCH 14 POLOZKACH: PS 19,1 · Demokrati 5,1 · Smer 16,6 · Rep 10,4 ·
 # Slovensko 9,9 · SaS 8,6 · Hlas 8,2 · KDH 7,3 · SNS 4,5 · Ali 4,4 · SR 2,1 ·
 # Pravda 2,9 · LSNS 0,5 · ostatne 3,3. Silnejsiu kontrolu 2 sa ziskat neda.
 # MANDATY V PDF NESEDIA s vlastnymi percentami AKO — zapisane su 46 pre koaliciu
 # (30 Smer · 18 Rep · 15 Slovensko · 14 SaS · 14 Hlas · 13 KDH, spolu 150), ale strany
 # nad kvorom scitaju 85,2 a 24,2/85,2*150 = 42,6, teda ~43. Ostatnych sest kresiel
 # sedi na desatinu, odchylka je len pri koalicii. Dashboard si mandaty rata sam, takze
 # na data to nema vplyv — pri tomto riadku vsak ukaze ~43, nie 46 z tlacovej spravy.
 # Zapisane do QA_report.md ako chyba na strane AKO, nie nasa.
 # Rozpad rozhodnutosti ide cez TURNOUT_AKO (rozhodnuti 69,3 %, nerozhodnuti 16,9 %,
 # nesli by 10,8 %, odmietli 3,0 % — spolu presne 100,0).
 dict(agency="AKO", d1=D("2026-11-18"), d2=D("2026-11-28"), sample="1,000", typ="poll",
      vals=dict(psdem=24.2, smer=17.2, rep=10.7, olano=8.7, sas=8.4, hlas=8.1,
                kdh=7.9, sns=4.4, ali=3.6, sr=3.1, lsns=0.5)),
 # ---------------------------------------------------------------------------
 # IXACTLY pre TV Markizu — NOVA AGENTURA v datasete (zaradena 23. 11. 2026).
 # Ixactly, s.r.o., Bratislava, clen ESOMAR, vlastne call centrum; analytik
 # Jakub Minarik. Narodny volebny model robi nepravidelne (nie mesacne).
 # Publikuje ho TV Markiza na tnlive.sk; agentura sama ho nezverejnuje.
 # Metodika: online + telefonicky (CAWI + CATI), N = 1000, hodnoty na jednu
 # desatinu vratane malych stran a polozky "Ina strana".
 # Cisla aj datumy zberu su LEN V GRAFOCH, nie v texte clanku — citat ich treba
 # z obrazkov (cdn.cra.cz .webp) alebo z Flourish grafov, ako pri SCIO.
 #
 # Vlna 4/2026 — zber 15.–22. 4. 2026, N = 1000, online + telefonicky.
 # Zdroj: tnlive.sk clanok 1027319 (publ. 27. 4. 2026), grafy
 # cdn.cra.cz d89839f3-...-7ced1cd55071.webp a 31ca3e85-...-d34b000d8464.webp;
 # patricka grafu: "Ixactly pre TV Markiza, 1000 respondentov, online +
 # telefonicky, zber dat 15. - 22. Aprila 2026".
 # Kontrola 1: 13 polozok z grafu scita 99,9 %. Bez Prava na pravdu (1,3, ide
 # cez PRAVDA) a bez "Ina strana" (1,3) scitaju vals 97,3 %.
 # Kontrola 2 (clanok): "Smer vedie, PS druhe, obe atakuju 20 %" (19,5 / 18,0),
 # "Republika vyse 11 %" (11,6), "okolo siestich percent tri strany: SaS, KDH,
 # Demokrati" (6,7 / 6,4 / 6,3), SNS pod hranicou (4,0) — sedi bod po bode.
 # Krizova kontrola mandatov: strany nad 5 % scitaju 86,2; Smer 34 + Republika 20
 # + Hlas 15 = 69, do vacsiny 76 chyba 7 — clanok uvadza presne "potreboval by
 # este sedem poslancov".
 dict(agency="Ixactly", d1=D("2026-04-15"), d2=D("2026-04-22"), sample="1,000", typ="poll",
      vals=dict(smer=19.5, ps=18.0, rep=11.6, olano=9.1, hlas=8.6, sas=6.7,
                kdh=6.4, dem=6.3, sns=4.0, ali=3.6, sr=3.5)),
 # Vlna 7/2026 — zber 27. 7. – 1. 8. 2026, N = 1000.
 # Zdroj: tnlive.sk clanok 1044915 (publ. 7. 8. 2026), Flourish 29910688;
 # patricka grafu: "Zdroj: ixactly pre TV Markiza, N=1000, Zber dat: 27.7. –
 # 01.8. 2026".
 # Kontrola 1: 13 poloziek z grafu scita 99,9 %; vals bez Prava na pravdu (2,1)
 # a "Ina strana" (0,4) scitaju 97,4 %.
 # Kontrola 2: clanok uvadza, ze do parlamentu by sa dostalo osem stran — nad
 # 5 % je presne osem stran (PS, Smer, Republika, Slovensko, Hlas, SaS,
 # Demokrati, KDH). Sedi.
 dict(agency="Ixactly", d1=D("2026-07-27"), d2=D("2026-08-01"), sample="1,000", typ="poll",
      vals=dict(ps=18.6, smer=18.4, rep=12.0, olano=9.5, hlas=9.2, sas=7.8,
                dem=5.9, kdh=5.9, sr=4.0, sns=3.8, ali=2.3)),
 # Vlna 8/2026 — zber 27. 8. – 2. 9. 2026, N = 1000.
 # Zdroj: tnlive.sk clanok 1050061 (publ. 8. 9. 2026), Flourish 30187898
 # (preferencie) a 30187985 (mandaty); patricka grafu: "Zdroj: Ixactly pre TV
 # Markiza, N=1000, Zber dat: 27.8. – 2.9. 2026".
 # Kontrola 1: 13 poloziek z grafu scita presne 100,0 %; vals bez Prava na pravdu
 # (2,3) a "Ina strana" (0,4) scitaju 97,3 %.
 # Kontrola 2: clanok "dve najsilnejsie strany deli len desatina percenta"
 # (18,2 vs 18,1), "Republika viac ako 12 percent" (12,2), "Hnutie Slovensko
 # a Hlas necelych 10 percent" (9,7 a 9,1) — sedi.
 # Krizova kontrola mandatov: strany nad 5 % scitaju 87,3; PS 31 + SaS 15 +
 # Demokrati 10 + KDH 10 + Slovensko 17 = 83, co je presne cislo z clanku,
 # a PS aj Smer maju zhodne 31 kresiel ("rovnake mnozstvo kresiel").
 # Spatna kontrola oproti oktobrovej vlne (zatial nezapisanej, viz QA): analytik
 # k nej povedal "od augusta sa ziadna strana nepohla o viac ako 1,1 percenta" —
 # najvacsi posun medzi touto vlnou a oktobrovymi cislami je PS -1,1. Sedi.
 dict(agency="Ixactly", d1=D("2026-08-27"), d2=D("2026-09-02"), sample="1,000", typ="poll",
      vals=dict(ps=18.2, smer=18.1, rep=12.2, olano=9.7, hlas=9.1, sas=8.8,
                dem=5.6, kdh=5.6, sr=4.4, sns=3.5, ali=2.1)),
 # NMS december 2026 — zber 3.-7. 12. 2026, N = 1002, online.
 # Zdroj: nms.global/sk/volebny-model-december-2026 (publ. 9. 12. 2026) a graf
 # Flourish 31179984 ("Volebny model - Interval spolahlivosti"), podtitulok
 # "N=1002, online prieskum, obdobie zberu 03. 12. - 07. 12. 2026".
 # NMS po prvy raz meria PS a Demokratov ako JEDEN subjekt ("Progresivne Slovensko
 # a Demokrati", 25,0 %) -> hodnota ide do `psdem`, `ps`/`dem` zostavaju prazdne
 # (psdem_merane = 1). Stvrta agentura po Ipsose, Focuse a SCIO/AKO.
 # Pozn. k nazvom: "Magyar Szovetseg" = ali, "Sme rodina a Sulikovci" = sr
 # (NMS ich v tejto vlne meria spolu), "Strana vidieka" 0,4 ide do oth.
 # Kontrola 1: 15 poloziek grafu scita 99,1 %; vals bez Prava na pravdu (3,4)
 # scitaju 95,7 %.
 # Kontrola 2 (medzimesacne zmeny uvadzane v grafe NMS vs. novembrovy riadok
 # v datasete): Smer -1,5 (17,9 -> 16,4), Republika +0,5 (13,0 -> 13,5),
 # Hlas +0,4 (7,4 -> 7,8), KDH +0,4 (5,0 -> 5,4), Pravo na pravdu +0,4
 # (3,0 -> 3,4), Sme rodina -0,5 (2,3 -> 1,8), LSNS -0,4 (1,1 -> 0,7),
 # psdem +0,9 (24,1 -> 25,0), ucast +2,0 (59,8 -> 61,8) — vsetko sedi presne.
 # Pri Slovensku, SaS, Madarskej aliancii, Za ludi a SNS je rozdiel medzi
 # uvadzanou zmenou a datasetom 0,1 p.b. (NMS zaokruhluje zmenu z nezaokruhlenych
 # hodnot); smer zmeny sedi vsade. Novembrovy riadok datasetu bol pri tejto
 # prilezitosti overeny proti vlastnemu grafu NMS (Flourish 30851792) a je
 # s nim zhodny na desatinu pri vsetkych stranach.
 # Krizova kontrola mandatov: strany nad kvorom scitaju 85,0; clanok uvadza
 # PS a Demokrati 44, Smer 29, Republika 24, Slovensko 17, Hlas 14, SaS 13,
 # KDH 9 — spolu 150.
 dict(agency="NMS", d1=D("2026-12-03"), d2=D("2026-12-07"), sample="1,002", typ="poll",
      vals=dict(psdem=25.0, smer=16.4, rep=13.5, olano=9.5, hlas=7.8, sas=7.4,
                kdh=5.4, ali=3.8, zl=1.9, sr=1.8, sns=1.6, lsns=0.7, ku=0.5)),
 # Infostat december 2026 — PDF „Volebné preferencie – december 2026" (Centrum sociálnych
 # výskumov pri Infostate), zber 7.–11. 12. 2026, CAPI, n = 1 007, kvótne reprezentatívna
 # vzorka (pohlavie, vek, vzdelanie, národnosť, kraj). Zdroj: infostat.sk/csv/suhrnna-sprava
 # /pdf/Volebne_preferencie_december_2026.pdf; nezávisle potvrdené topky.sk (článok 9584783,
 # 18. 12. 2026) a hlavnespravy.sk (4623276) — obe uvádzajú rovnaké hodnoty.
 # PRVÝ MERANÝ psdem pri Infostate: PDF uvádza „Progresívne Slovensko a Demokrati" ako
 # jeden subjekt (21,2), preto psdem=21.2 a ps/dem ostávajú prázdne.
 # Kontrola 1: menované strany sčitajú 99,8 % — v norme.
 # Kontrola 2: PDF medzimesačné zmeny ani porovnávací stĺpec neuvádza. Proti novembrovému
 # riadku Infostatu (zber 2.–6. 11. 2026): Smer +1,5 (17,4 -> 18,9) · Slovensko +1,0
 # (8,9 -> 9,9) · Hlas 0,0 (9,5) · Republika -0,8 (9,7 -> 8,9) · SaS +0,3 (8,6 -> 8,9) ·
 # KDH 0,0 (8,1) · Aliancia +0,2 (4,6 -> 4,8) · SNS +0,7 (2,0 -> 2,7) · Sme rodina -0,8
 # (2,9 -> 2,1) · Právo na pravdu +0,1 (2,2 -> 2,3) — všetko malé a konzistentné.
 # psdem 21,2 oproti dopočítaným 24,7 v novembri je prechod z dopočtu na meranú koalíciu,
 # nie reálny prepad.
 # Deklarovaná účasť 67,9 % (34,0 určite + 33,9 pravdepodobne) -> TURNOUT_INFOSTAT.
 # Právo na pravdu 2,3 ide cez PRAVDA; Taraba – Rozvoj Slovenska 1,2 -> oth.
 dict(agency="Infostat", d1=D("2026-12-07"), d2=D("2026-12-11"), sample="1,007", typ="poll",
      vals=dict(psdem=21.2, smer=18.9, olano=9.9, hlas=9.5, rep=8.9, sas=8.9, kdh=8.1,
                ali=4.8, sns=2.7, sr=2.1, lsns=1.3)),
 # SANEP december 2026 — prieskum pre ta3 (zber 11.–17. 12. 2026, CAWI, n = 2 300, 18+,
 # štat. odchýlka +/- 1,5 %). Zdroje: ta3.com (článok 1089279, publ. 21. 12. 2026) a
 # pravda.sk (článok 2101659) — obe uvádzajú zhodné hodnoty pri všetkých 12 položkách.
 # PRVÝ MERANÝ psdem pri SANEP-e: koalícia je v prieskume jeden subjekt (21,3),
 # ps/dem ostávajú prázdne.
 # Kontrola 1: menované strany sčitajú 96,6 % — v norme (model rozhodnutých, 71,4 %
 # rozhodnutých, 11,3 % nerozhodnutých, 17,3 % by nešlo voliť).
 # Kontrola 2: proti novembrovému riadku SANEP (zber 16.–20. 11. 2026): Smer +0,2
 # (18,3 -> 18,5) · Republika +0,5 (11,9 -> 12,4) · Slovensko +0,7 (9,1 -> 9,8) ·
 # SaS +0,5 (7,6 -> 8,1) · Hlas +0,7 (7,3 -> 8,0) · KDH -0,2 (6,1 -> 5,9) ·
 # Aliancia +0,1 (3,7 -> 3,8) · Sme rodina -0,3 (3,2 -> 2,9) · SNS -0,1 (2,8 -> 2,7) ·
 # KÚ +0,1 (1,0 -> 1,1) · Právo na pravdu +0,2 (1,9 -> 2,1) — drobné posuny.
 # psdem 21,3 oproti dopočítaným 23,0 sedí s titulkom „spojenie PS s Demokratmi zatiaľ
 # celkom nefunguje".
 dict(agency="SANEP", d1=D("2026-12-11"), d2=D("2026-12-17"), sample="2,300", typ="poll",
      vals=dict(psdem=21.3, smer=18.5, rep=12.4, olano=9.8, sas=8.1, hlas=8.0, kdh=5.9,
                ali=3.8, sr=2.9, sns=2.7, ku=1.1)),
 # AKO december 2026 — tlacova sprava ag.AKO_VOLEBNE-PREF-DECEMBER-2026-tlacova-sprava-FINAL_.pdf
 # (ako.sk, /wp-content/uploads/2026/12/), zber 11.-17. 12. 2026 telefonicky, n = 1 000.
 # Koalicia PS a Demokrati merana ako jeden subjekt (24,0) -> psdem, ps/dem prazdne.
 # Kontrola 1: menovane strany vratane Prava na pravdu scitaju 99,1 %; zvysok 0,9 % =
 # Strana vidieka 0,4 + Pcolinsky - Bratia Slovenska 0,3 + KSS 0,2 -> oth (dopocet).
 # Kontrola 2 (porovnavaci stlpec s novembrom v PDF proti datasetu, zber 18.-28. 11. 2026):
 # PS+Dem 24,2 · Smer 17,2 · Republika 10,7 · Slovensko 8,7 · SaS 8,4 · Hlas 8,1 ·
 # KDH 7,9 · Madarska aliancia 3,6 · SNS 4,4 · Pravo na pravdu 2,0 · Sme rodina 3,1 ·
 # Pcolinsky 0,3 · LSNS 0,5 — vsetkych 13 hodnot sedi s datasetom presne.
 # Krizova kontrola mandatov: 42+30+17+17+16+14+14 = 150; psdem 24,0/85,8*150 = 42,0 ✓.
 dict(agency="AKO", d1=D("2026-12-11"), d2=D("2026-12-17"), sample="1,000", typ="poll",
      vals=dict(psdem=24.0, smer=16.8, rep=10.0, olano=9.6, sas=8.9, hlas=8.3, kdh=8.2,
                ali=4.7, sns=4.5, sr=1.5, lsns=0.1)),
]


# ---------------- Opravy po QA kontrole (27. 7. 2026) ----------------
# Podrobnosti a zdroje: QA_report.md. Kľúč = (agentúra, koniec zberu).
CORRECTIONS = {
 # Zostavaju uz len opravy HODNOT proti primarnym zdrojom. Vsetkych 49 poloziek, ktore
 # riesili priradenie stlpcov, sa 28. 7. 2026 zmazalo — po prepise raw_*.txt so znackou
 # zlucenia (@N) ich parser odvodi priamo zo zdroja. Overene regresne: bez nich je
 # polls_sk.csv bajt na bajt rovnaky. Detaily: QA_report.md, sekcia A.
 ("AKO",        "2023-04-11"): {"dv": None},                          # Wikipedia uvadza DV 0,5; tlacova sprava AKO ju neuvadza — ponechane bez DV
 ("Vo\u013eby 2020", "2020-02-29"): {"vlast": 2.93},                       # Vlast: sekcia C stlpec `vlast` nema, doplnene zo SU SR
 ("Vo\u013eby 2016", "2016-03-05"): {"ali": 4.04},                         # Wikipedia zaokruhluje na 4,1; SU SR uvadza 4,04
 ("Focus",      "2026-05-11"): {"olano": 9.6},                        # bolo 9,4; potvrdene Focusom aj STVR
 ("Focus",      "2023-02-08"): {"sr": 8.0},                           # bolo 7,7; potvrdene tlacovou spravou

 # SANEP 9.–16. 7. 2023 (n = 1 542) — Wikipédia malé strany neuvádza, doplnené z článku
 # Pravda/ta3 (21. 7. 2023). Všetkých 9 hodnôt, ktoré dataset už mal, sedí do desatiny.
 # Po doplnení riadok sčíta 98,5 %, `oth` sa dopočíta na 1,5 (OTH_RESIDUAL_EXTRA).
 ("SANEP",      "2023-07-16"): {"dem": 3.4, "ali": 2.9, "lsns": 2.0, "mh": 1.3},

 # SANEP 21.–28. 6. 2023 (n = 1 671) — doplnené z článku Pravda/ta3 (673398). Sedí 8 z 8
 # hodnôt, ktoré dataset mal (vrátane Smer 18,6). Modrí+Most-Híd a Za ľudí článok uvádza
 # dvakrát a protirečivo (0,8/0,8 vs 1,2/1,1), preto sa NEDOPĹŇAJÚ a riadok zostáva neúplný.
 ("SANEP",      "2023-06-28"): {"sns": 4.8, "dem": 3.1, "lsns": 2.2, "ali": 2.1},

 # NMS 4.–9. 3. 2026 — Za ľudí a KÚ mal dataset prehodené. Primárny zdroj (graf Flourish
 # v článku NMS „Volebný model marec 2026", vizualizácia 27959720) uvádza Za ľudí 1,9
 # a Kresťanskú úniu 0,6; zvyšných 13 hodnôt riadku sedí do desatiny. Kontrola: rovnaký graf
 # pre 1/2026, 2/2026 a 4/2026 sedí s datasetom presne, odchýlka je len v marci.
 ("NMS",        "2026-03-09"): {"zl": 1.9, "ku": 0.6},

 # NMS 9/2026 a 10/2026 — SNS a Za ľudí článok NMS číslami neuvádza (zhrnie ich ako
 # „ostatné subjekty"), hodnoty sú z primárneho grafu NMS (Flourish 30851791, pole
 # _Flourish_data, crawl 11. 11. 2026). Rovnaký graf sedí do 0,05 p.b. so VŠETKÝMI
 # hodnotami, ktoré dataset pre NMS už má, vo všetkých 32 mesiacoch od 1/2024 okrem
 # dvoch (pozri QA_report.md, otvorené veci), takže mapovanie mesiac -> riadok je overené.
 # Po doplnení: 9/2026 sčíta 97,9 % (`oth` 2,1), 10/2026 sčíta 98,1 % (`oth` 1,9).
 ("NMS",        "2026-09-07"): {"sns": 1.9, "zl": 1.6},
 ("NMS",        "2026-10-05"): {"sns": 1.5, "zl": 1.9},

 # Focus 10/2026 a 11/2026 — Konzervatívci/Kresťanská únia mali vlastný riadok v oficiálnej
 # tlačovej tabuľke Focusu (FB Focus, „Volebné preferencie – november 2026" pre 360.sk;
 # tabuľka uvádza aj októbrový stĺpec), ale dataset ich mal schované v `oth`. Septembrový
 # Focus ich vypísaný má (ku 0,4), takže krivka KÚ mala dieru. Hodnoty: X/26 0,3 · XI/26 0,6.
 # Kontrola: obidva stĺpce tabuľky sčítajú presne 100,0 % a všetkých 13 (resp. 14) ostatných
 # hodnôt sedí s datasetom na desatinu. `oth` sa dopočíta sám (2,3 -> 1,7, resp. 1,6 -> 1,3).
 ("Focus",      "2026-10-19"): {"ku": 0.3},
 ("Focus",      "2026-11-24"): {"ku": 0.6},
}

# Riadky, kde zdroj preukázateľne neuvádza všetky strany, takže súčet nedosahuje 100 %.
# V CSV/JSON dostanú stĺpec `neuplny` = 1, aby sa dali v dashboarde odlíšiť od chýb.
INCOMPLETE = {
 ("SANEP",   "2023-06-28"),  # Modrí+Most-Híd a Za ľudí zdroj uvádza protirečivo; sčíta 95,0 %
 ("Infostat","2025-05-16"),  # PS a Smer neboli zverejnené; sčíta 50,6 %
}

# Prieskumy publikované v deň volieb = exit polly, nie predvolebné prieskumy.
EXITPOLLS = {("Median","2020-02-29"), ("Focus","2020-02-29"),
             ("Median","2023-09-30"), ("Focus","2023-09-30")}

# Riadky overené proti zdroju -> 'oth' sa dopočíta ako zvyšok do 100 %.
OTH_RESIDUAL_FROM  = "2026-01-01"
OTH_RESIDUAL_EXTRA = {("Ipsos","2025-03-14"), ("Focus","2025-11-18"),
                      ("NMS","2023-05-17"),   ("NMS","2023-09-09"),
                      ("Focus","2023-02-08"), ("AKO","2023-04-11"),
                      ("SANEP","2023-07-16"),
                      # SCIO 2025 — grafy SCIO uvadzaju vsetky merane subjekty,
                      # zvysok do 100 su strany bez vlastneho stlpca (Strana vidieka,
                      # Domov-NS, Narodna koalicia) -> dopocet `oth` je opravneny.
                      ("SCIO","2025-06-30"), ("SCIO","2025-09-22"),
                      ("SCIO","2025-10-16"), ("SCIO","2025-11-14"),
                      ("SCIO","2025-12-17")}

def apply_qa(recs, party_cols):
    """Opravy hodnôt, zlúčenie SMK->ali, typy riadkov, dopočet 'oth'."""
    log=[]
    for r in recs:
        key=(r["agency"], r["end"])
        for k,v in CORRECTIONS.get(key, {}).items():
            old=r.get(k)
            if v is None: r.pop(k, None)
            else: r[k]=v
            log.append(f"  oprava {r['agency']} {r['end']}: {k} {old} -> {v}")
        # SMK a Aliancia = jedna súvislá séria (SMK-MKP -> Szövetseg/Aliancia).
        # Mapovanie sa robí už v parseri (LEAF_MAP / SPAN_MAP), tu zostáva len poistka.
        if r.get("smk") is not None:
            raise SystemExit(f"stĺpec smk sa nemá objaviť po parseri: {key}")
        if key in INCOMPLETE:
            r["neuplny"]=1
        if key in EXITPOLLS:
            r["type"]="exitpoll"; log.append(f"  typ {r['agency']} {r['end']}: poll -> exitpoll")
        if r["agency"]=="Eurovoľby 2024":
            r["type"]="ep_election"; log.append("  typ Eurovoľby 2024: election -> ep_election")
        # dopočet 'oth'
        if key in INCOMPLETE:
            pass
        elif r["type"] in ("poll","exitpoll") and (r["end"]>=OTH_RESIDUAL_FROM or key in OTH_RESIDUAL_EXTRA):
            s=sum(v for c,v in r.items() if c in party_cols and c!="oth" and isinstance(v,(int,float)))
            res=round(100.0-s, 2)
            if 0.0<=res<=9.0:
                if abs((r.get("oth") or 0)-res)>0.049:
                    log.append(f"  oth {r['agency']} {r['end']}: {r.get('oth')} -> {res}")
                r["oth"]=res
            else:
                log.append(f"  ! oth {r['agency']} {r['end']}: zvysok {res} mimo rozsahu, nechávam {r.get('oth')}")
    print("QA opravy:")
    for l in log: print(l)
    return recs


# ---------------- Účasť / nerozhodnutí (z tlačových správ agentúr) ----------------
# Agentúry to publikujú rôzne, preto sa ukladá tak, ako to zverejňujú, a `ucast_typ` hovorí čo to je:
#   "rozhodnuti"  = podiel rozhodnutých voličov (AKO: 100 - nerozhodnutí - nešli by - odmietli)
#   "deklarovana" = deklarovaná volebná účasť (NMS)
#   "volby"       = skutočná účasť vo voľbách (ŠÚ SR)
# POZOR: okrem AKO júl 2026 (overené z PDF tlačovej správy) je séria zozbieraná zo sekundárnych
# zhrnutí a čaká na kontrolu proti primárnym zdrojom — viď QA_report.md.

# AKO — plný rozpad, kľúč = koniec zberu
TURNOUT_AKO = {
 "2025-05-26": dict(nerozhodnuti=12.1, nesli_by=13.4, odmietli=3.2),
 "2026-03-18": dict(nerozhodnuti=19.3, nesli_by=12.1, odmietli=4.9),
 "2026-05-21": dict(nerozhodnuti=21.2, nesli_by=10.3, odmietli=4.0),
 "2026-06-18": dict(nerozhodnuti=23.5, nesli_by=10.5, odmietli=3.2),
 "2026-07-14": dict(nerozhodnuti=23.0, nesli_by=9.9,  odmietli=1.8),
 "2026-08-14": dict(nerozhodnuti=22.2, nesli_by=5.8,  odmietli=3.4),
 "2026-09-21": dict(nerozhodnuti=14.6, nesli_by=11.1, odmietli=1.3),
 "2026-10-28": dict(nerozhodnuti=19.1, nesli_by=9.1,  odmietli=5.0),
 "2026-11-28": dict(nerozhodnuti=16.9, nesli_by=10.8, odmietli=3.0),
 "2026-12-17": dict(nerozhodnuti=20.3, nesli_by=12.4, odmietli=3.4),
}

# NMS — deklarovaná volebná účasť, kľúč = rok-mesiac konca zberu
TURNOUT_NMS = {
 # overené priamo z článkov NMS (crawl 27. 7. 2026); "*" = nepodarilo sa vyčítať z textu článku
 "2024-05":61.3, "2024-06":54.8, "2024-07":58.4, "2024-08":59.6, "2024-09":58.9,
 "2024-10":58.9, "2024-11":59.2, "2024-12":59.2,
 "2025-01":60.1, "2025-03":59.8, "2025-04":59.8, "2025-08":62.5, "2025-09":61.1,
 "2025-10":62.6, "2025-11":61.9, "2025-12":60.2,
 "2026-02":60.8, "2026-03":59.7, "2026-04":61.9, "2026-05":60.9, "2026-06":59.0,
 "2026-07":60.8, "2026-08":59.7, "2026-09":61.0,
 "2026-10":58.7,  # "Deklarovana volebna ucast je na urovni 58,7 percenta" — clanok NMS 10/2026
 "2026-11":59.8,  # "Deklarovana volebna ucast je na urovni 59,8 percenta" — clanok NMS 11/2026
 "2026-12":61.8,  # "Deklarovana volebna ucast je na urovni 61,8 percenta opravnenych volicov" — clanok NMS 12/2026
 # doplnené 28. 7. 2026 z primárnych článkov NMS:
 "2025-02":62.0,   # „Deklarovaná volebná účasť je na úrovni 62 %" — primárny článok NMS.
                   # Sekundárne zhrnutie uvádzalo 59,8; rozpor rozhodnutý v prospech NMS.
 "2025-05":59.9,   # „Deklarovaná volebná účasť je na úrovni 59,9 %" — primárny článok NMS
 # Stále chýbajú (hodnota sa v zdroji neuvádza ako absolútne číslo):
 #   2025-06 — článok hovorí len „narástla o 2 p.b."
 #   2026-01 — článok hovorí len „takmer nezmenená oproti decembru"
 #   2025-07 — článok účasť vôbec nespomína
 #   2024-01, 2024-02 — články na nms.global/sk už nie sú dostupné (HTTP 404)
}

# Focus — agentúra zverejňuje len podiel „nešlo by voliť" a „neviem"; `ucast` je zvyšok,
# teda podiel respondentov, ktorí menovali stranu. POZOR: Focus pod tabuľkou výslovne píše
# „Tento údaj NIE JE odhadom predpokladanej účasti na voľbách" — preto `ucast_typ`
# = "rozhodnuti", nie "deklarovana". Kľúč = koniec zberu. Zdroj: focus-research.sk/archiv.
TURNOUT_FOCUS = {
 "2022-05-31": dict(nesli_by=15.8, nerozhodnuti=18.0),  # Focus uvádza rozhodnutých 66,2 %
 "2025-11-18": dict(nesli_by=14.5, nerozhodnuti=15.2),
 "2025-12-09": dict(nesli_by=16.7, nerozhodnuti=12.2),
 "2026-02-09": dict(nesli_by=16.8, nerozhodnuti=14.0),
 "2026-03-27": dict(nesli_by=16.0, nerozhodnuti=10.4),
 "2026-05-11": dict(nesli_by=13.8, nerozhodnuti=15.3),
 "2026-06-29": dict(nesli_by=13.3, nerozhodnuti=13.4),
 "2026-11-24": dict(nesli_by=10.9, nerozhodnuti=14.5),  # rozhodnutych 74,6 % (clanok: nie je to odhad ucasti)
}

# Infostat / CSV — deklarovaná účasť vrátane odpovede „pravdepodobne by som išiel“,
# preto vychádza systematicky vyššie než u AKO aj NMS. Kľúč = rok-mesiac konca zberu.
TURNOUT_INFOSTAT = {"2025-11":68.6, "2026-01":66.4, "2026-03":68.0,
                    "2026-07":64.0,  # PDF 7/2026: 64 % (32,4 určite + 31,6 pravdepodobne)
                    "2026-08":65.2,  # PDF 8/2026: 65,2 % (31,1 určite + 34,1 pravdepodobne)
                    "2026-09":66.4,  # PDF 9/2026: 66,4 % (31,8 určite + 34,6 pravdepodobne)
                    "2026-10":66.1,  # PDF 10/2026: 66,1 % (31,6 určite + 34,5 pravdepodobne)
                    "2026-11":68.8,  # PDF 11/2026: 68,8 % (33,3 určite + 35,5 pravdepodobne)
                    "2026-12":67.9}  # PDF 12/2026: 67,9 % (34,0 určite + 33,9 pravdepodobne)

# Skutočná účasť vo voľbách (ŠÚ SR)
TURNOUT_ELECTION = {"2016-03-05":59.82, "2020-02-29":65.80, "2023-09-30":68.51}


# Právo na pravdu (Zoroslav Kollár, od 2025) — vlastný stĺpec od r. 2026.
# Primárne: AKO jún a júl 2026 (PDF), Infostat marec 2026 (PDF), NMS júl 2026 (článok).
# Ostatné z agregátora PolitPro — označené v QA_report.md ako čakajúce na kontrolu.
PRAVDA = {
 ("NMS","2026-01-11"):1.5, ("Ipsos","2026-01-20"):1.7, ("AKO","2026-01-20"):2.6,
 ("NMS","2026-02-08"):2.0, ("Focus","2026-02-09"):1.9, ("AKO","2026-02-19"):2.2,
 ("Ipsos","2026-02-20"):1.3,
 ("NMS","2026-03-09"):1.6, ("Infostat","2026-03-13"):1.0, ("AKO","2026-03-18"):2.3,
 ("NMS","2026-04-13"):1.6, ("Ipsos","2026-04-22"):1.4,
 ("NMS","2026-05-10"):2.7, ("Focus","2026-05-11"):2.0, ("AKO","2026-05-21"):2.1,
 ("AKO","2026-06-18"):2.3, ("Focus","2026-06-29"):2.7,
 ("NMS","2026-07-06"):2.3, ("AKO","2026-07-14"):2.8, ("Infostat","2026-07-17"):1.5,
 ("NMS","2026-08-10"):3.6, ("Infostat","2026-08-07"):1.9, ("Ipsos","2026-08-23"):3.1,
 ("AKO","2026-08-14"):2.9,
 ("NMS","2026-09-07"):2.1, ("Focus","2026-09-07"):2.8,
 ("Infostat","2026-09-04"):3.5,
 ("Ipsos","2026-09-22"):2.2, ("AKO","2026-09-21"):2.7,
 ("NMS","2026-10-05"):2.3, ("Infostat","2026-10-09"):2.4,
 ("AKO","2026-10-28"):2.9, ("SANEP","2026-10-26"):1.6,
 ("Focus","2026-10-19"):2.7, ("Ipsos","2026-10-19"):3.3,
 ("NMS","2026-11-08"):3.0, ("Infostat","2026-11-06"):2.2,
 ("NMS","2026-12-07"):3.4,
 ("Ipsos","2026-11-20"):2.4,
 ("SANEP","2026-11-20"):1.9, ("Focus","2026-11-24"):3.1,
 ("Ixactly","2026-04-22"):1.3, ("Ixactly","2026-08-01"):2.1,
 ("Ixactly","2026-09-02"):2.3,
 # NMS 6/2026 chybalo — doplnene z primarneho grafu NMS (Flourish 30851791), kde ma
 # Pravo na pravdu 2,7; zvysok riadku sedi s grafom presne.
 ("NMS","2026-06-08"):2.7,
 # SCIO — hodnoty z grafov tlacovych sprav (do 8/2025 strana v modeli SCIO nefiguruje)
 ("SCIO","2025-09-22"):3.17, ("SCIO","2025-10-16"):2.80, ("SCIO","2025-11-14"):1.36,
 ("SCIO","2025-12-17"):1.74, ("SCIO","2026-01-27"):2.85, ("SCIO","2026-02-24"):2.32,
 ("SCIO","2026-03-31"):1.66, ("SCIO","2026-05-11"):2.67, ("SCIO","2026-06-04"):1.81,
 ("SCIO","2026-07-13"):2.97, ("SCIO","2026-09-03"):3.95, ("SCIO","2026-09-30"):2.90,
 ("SCIO","2026-11-24"):3.05,
 ("AKO","2026-11-28"):2.0,
 ("Infostat","2026-12-11"):2.3, ("SANEP","2026-12-17"):2.1,
 ("AKO","2026-12-17"):2.5,
}

def apply_pravda(recs):
    n=0
    for r in recs:
        v=PRAVDA.get((r["agency"], r["end"]))
        if v is not None:
            r["pravda"]=v
            if r.get("oth") is not None: r["oth"]=round(r["oth"]-v, 2)
            n+=1
    print(f"Právo na pravdu doplnené pri {n} riadkoch")
    return recs

def apply_turnout(recs):
    n=0
    for r in recs:
        end=r["end"]
        if r["agency"]=="AKO" and end in TURNOUT_AKO:
            d=TURNOUT_AKO[end]
            r.update(d)
            r["ucast"]=round(100.0-d["nerozhodnuti"]-d["nesli_by"]-d["odmietli"], 2)
            r["ucast_typ"]="rozhodnuti"; n+=1
        elif r["agency"]=="NMS" and end[:7] in TURNOUT_NMS:
            r["ucast"]=TURNOUT_NMS[end[:7]]; r["ucast_typ"]="deklarovana"; n+=1
        elif r["agency"]=="Focus" and end in TURNOUT_FOCUS:
            d=TURNOUT_FOCUS[end]
            r.update(d)
            r["ucast"]=round(100.0-d["nerozhodnuti"]-d["nesli_by"], 2)
            r["ucast_typ"]="rozhodnuti"; n+=1
        elif r["agency"]=="Infostat" and end[:7] in TURNOUT_INFOSTAT:
            r["ucast"]=TURNOUT_INFOSTAT[end[:7]]; r["ucast_typ"]="deklarovana_sirsia"; n+=1
        elif r["type"]=="election" and end in TURNOUT_ELECTION:
            r["ucast"]=TURNOUT_ELECTION[end]; r["ucast_typ"]="volby"; n+=1
    print(f"účasť doplnená pri {n} riadkoch")
    return recs

# farby zosvetlené pre tmavý fialový podklad (aby boli čitateľné na #3b2359)
PARTY_META = {
 "smer": ("Smer-SD", "#ff7b80"),
 "hlas": ("Hlas-SD", "#e0a0a0"),
 "psdem":("PS + Demokrati", "#0e8fc4"),
 "ps":   ("PS", "#2ccbef"),
 "olano":("Slovensko (OĽaNO)", "#a9dc5f"),
 "sas":  ("SaS", "#d3ec3a"),
 "kdh":  ("KDH", "#f5bb64"),
 "sns":  ("SNS", "#6f9fe0"),
 "rep":  ("Republika", "#4faa4a"),
 "ali":  ("SMK / Maď. aliancia", "#c79ada"),
 "dem":  ("Demokrati", "#5fb2ea"),
 "sr":   ("Sme rodina", "#f8d34a"),
 "lsns": ("ĽSNS", "#3aa87a"),
 "zl":   ("Za ľudí", "#f07ec0"),
 "ku":   ("KÚ", "#b6b6b6"),
 "spolu":("SPOLU", "#8dbdea"),
 "modri":("Modrí, Európske Slovensko", "#8a7ff0"),
 "dv":   ("Dobrá voľba", "#93c9c9"),
 "mf":   ("Maď. fórum", "#cfb2e4"),
 "mh":   ("Most-Híd", "#ff9d55"),
 "siet": ("SIEŤ", "#57c3ef"),
 "vlast":("Vlasť", "#c78d52"),
 "pravda":("Právo na pravdu", "#d98f6a"),
 "oth":  ("Iné", "#c8c8c8"),
}

VERZIA = "2026-12-22.1"   # meniť pri každej zmene dát; zapisuje sa do JSON aj do index.html


# ---------------- Koalícia PS + Demokrati ----------------
# Od novembra 2026 agentúry zaraďujú PS a Demokratov do merania ako JEDEN subjekt
# (prvý Ipsos, zber 16.–20. 11. 2026). Pre staršie prieskumy koaličná hodnota
# neexistuje — dá sa len dopočítať ako súčet samostatne meraných strán, čo NIE JE
# to isté ako meranie koalície. Dashboard preto kreslí dopočítaný úsek čiarkovane
# a meraný plne; rozlišuje ich stĺpec `psdem_merane` (1 = merané, 0 = dopočet).
#
# Dopočet sa robí až PO apply_qa (teda po dopočte `oth`), aby sa koalícia
# nezapočítala dvakrát: v tom momente je `psdem` vyplnené len tam, kde ho agentúra
# naozaj merala, a do súčtu pre `oth` teda vstupuje správne ako samostatný subjekt.
# Dopočítava sa všade, kde je nameraná hodnota PS — teda aj pred vznikom Demokratov
# (prvé meranie Demokratov je 16. 1. 2023), kde sa súčet rovná samotnému PS. Vďaka tomu
# je séria súvislá aj v blokovom pohľade a v pásoch demokratického bloku; že ide
# o dopočet, je v grafe vidieť podľa čiarkovanej čiary a v tooltipe.

def apply_psdem(recs):
    first_merane = None
    n_der = 0
    for r in recs:
        if r.get("psdem") is not None:
            r["psdem_merane"] = 1
            if first_merane is None or r["mid"] < first_merane:
                first_merane = r["mid"]
            continue
        if r.get("ps") is None:
            continue
        r["psdem"] = round(r["ps"] + (r.get("dem") or 0), 2)
        r["psdem_merane"] = 0
        n_der += 1
    print(f"koalícia PS+Demokrati: {n_der} dopočítaných riadkov, "
          f"prvé meranie {first_merane}")
    return recs, first_merane

def main():
    f1,p1=parse_file1()
    f2,p2=parse_file2()
    f3,p3=parse_file3()
    # dedupe: 2023 election in both files1&2; 2020 election in files2&3 -> keep one
    f2=[r for r in f2 if not (r["typ"]=="election" and r["d1"].year==2023)]
    f3=[r for r in f3 if not (r["typ"]=="election" and r["d1"].year==2020)]
    NORM={"Ako":"AKO","Polis Slovakia":"Polis","2023 elections":"Voľby 2023",
          "2023 election":"Voľby 2023","2020 elections":"Voľby 2020",
          "2016 elections":"Voľby 2016","European election":"Eurovoľby 2024"}
    for r in f1+f2+f3: r["agency"]=NORM.get(r["agency"], r["agency"])
    print(f"file3 rows: {len(f3)} ok, {len(p3)} problems")
    for p in p3: print("  P3!", p)
    allr = f3+f2+f1+EXTRA
    allr.sort(key=lambda r:(r["d2"],r["d1"]))
    print(f"file1 rows: {len(f1)} ok, {len(p1)} problems")
    for p in p1: print("  P1!", p)
    print(f"file2 rows: {len(f2)} ok, {len(p2)} problems")
    for p in p2: print("  P2!", p)
    # dedupe check + export
    recs=[]
    for r in allr:
        mid = r["d1"] + (r["d2"]-r["d1"])//2
        recs.append(dict(agency=r["agency"], start=r["d1"].isoformat(), end=r["d2"].isoformat(),
                         mid=mid.isoformat(), sample=r["sample"].replace("—",""), type=r["typ"],
                         **{k:v for k,v in r["vals"].items()}))
    PARTY_COLS=set(PARTY_META.keys())
    recs=apply_qa(recs, PARTY_COLS)
    recs=apply_pravda(recs)
    recs=apply_turnout(recs)
    recs,psdem_od=apply_psdem(recs)
    TURN_COLS=["psdem_merane","ucast","ucast_typ","nerozhodnuti","nesli_by","odmietli","neuplny"]
    cols=["agency","start","end","mid","sample","type"]+list(PARTY_META.keys())+TURN_COLS
    with open(f"{BASE}/polls_sk.csv","w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f, fieldnames=cols); w.writeheader()
        for r in recs: w.writerow({c:r.get(c,"") for c in cols})
    with open(f"{BASE}/polls_sk.json","w",encoding="utf-8") as f:
        json.dump(dict(verzia=VERZIA, meta={k:dict(name=v[0],color=v[1]) for k,v in PARTY_META.items()},
                       psdem_od=psdem_od,
                       polls=recs), f, ensure_ascii=False, indent=1)
    print(f"VERZIA {VERZIA}")
    print(f"TOTAL exported: {len(recs)} rows, {recs[0]['mid']} .. {recs[-1]['mid']}")
    # per-agency counts
    from collections import Counter
    print(Counter(r["agency"] for r in recs))

if __name__=="__main__":
    main()
