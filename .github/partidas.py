# Partidas publicadas desde Proyecto Vice.
# Cada jugador publica con su cuenta de GitHub: un gist publico con la partida (partida.zip.b64, partida.json y
# foto.jpg.b64) y una incidencia "[partida] ..." con {"gist": "<id>"}. Esta tarea comprueba que el gist es de quien
# abre la incidencia, que el zip es una partida (SARCnnnn~<hash>/v<n>/{0,1,manifest}) y que la foto es un JPEG,
# saca mision, porcentaje y fecha de la cabecera de la partida (no se fia de lo que diga el jugador), sube la partida
# y la foto a la release "partidas" y la apunta en partidas.json. Despues comenta, cierra y bloquea la incidencia.
# Solo el dueno del repositorio puede moderar: etiqueta "oculta" (se oculta; al quitarla vuelve) y "borrar" (se
# quita de la lista y se borran sus archivos). Nada de la incidencia pasa por el shell: todo se lee aqui del evento.
# Buzon (2.19.62): con solo el permiso de gists el jugador no puede abrir incidencias, asi que el launcher deja un
# comentario con {"gist": "<id>"} en un gist publico del dueno (motores.json config.partidasBuzon). Cada 5 minutos
# esta tarea lee los comentarios nuevos (partidas.json "buzon_hechos" guarda los ya vistos) y hace lo mismo.
import base64, datetime, hashlib, io, json, os, re, struct, sys, time, urllib.error, urllib.request, zipfile

REPO = os.environ.get("GITHUB_REPOSITORY", "")
TOK = os.environ.get("GITHUB_TOKEN", "")
API = "https://api.github.com"
OWNER = REPO.split("/")[0].lower()
ENTRY = re.compile(r"^(SARC\d{4})~([0-9a-f]{16})/(v\d{1,6})/(0|1|manifest)$")
MAXZIP = 20 << 20
MAXFILE = 16 << 20
MAXFOTO = 1536 << 10


def req(method, url, data=None, ctype="application/json", raw=False, auth=True):
    h = {"Accept": "application/vnd.github+json", "User-Agent": "vice-partidas", "X-GitHub-Api-Version": "2022-11-28"}
    if auth:
        h["Authorization"] = "Bearer " + TOK
    body = None
    if data is not None:
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        h["Content-Type"] = ctype
    r = urllib.request.Request(url, data=body, method=method, headers=h)
    with urllib.request.urlopen(r, timeout=120) as resp:
        b = resp.read()
        if raw:
            return b
        return json.loads(b) if b else None


def fnv(s):
    h = 0xCBF29CE484222325
    for c in s.encode("ascii"):
        h ^= c
        h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return "%016x" % h


def cabecera(b):
    if len(b) < 0x28:
        raise ValueError("cabecera corta")
    ts = struct.unpack_from("<I", b, 0x10)[0]
    v = struct.unpack_from("<I", b, 0x18)[0]
    pct = max(0, min(100, int(round(((v >> 8) & 0xFFFF) / 1304.4))))
    n = (len(b) - 0x24) // 2 * 2
    m = b[0x24:0x24 + n].decode("utf-16-le", "replace")
    m = m.split("\0")[0].strip()
    auto = m.startswith("(") and 0 < m.find(")") < 20
    if auto:
        m = m[m.find(")") + 1:].strip()
    m = "".join(ch for ch in m if ch.isprintable())[:80]
    if not m:
        raise ValueError("sin mision")
    fecha = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return m, pct, fecha, auto


def validar_zip(zb):
    if len(zb) > MAXZIP:
        raise ValueError("partida demasiado grande")
    z = zipfile.ZipFile(io.BytesIO(zb))
    folder = ver = None
    files = {}
    for i in z.infolist():
        if i.is_dir():
            continue
        m = ENTRY.match(i.filename)
        if not m or m.group(2) != fnv(m.group(1)):
            raise ValueError("archivo inesperado en la partida")
        f = m.group(1) + "~" + m.group(2)
        if (folder and folder != f) or (ver and ver != m.group(3)):
            raise ValueError("mas de una partida en el zip")
        folder, ver = f, m.group(3)
        if i.file_size > MAXFILE or m.group(4) in files:
            raise ValueError("archivo demasiado grande o repetido")
        files[m.group(4)] = z.read(i)
    if set(files) != {"0", "1", "manifest"}:
        raise ValueError("faltan archivos de la partida")
    if not files["0"].startswith(b"ASAV"):
        raise ValueError("la partida no es del juego")
    return folder[:8], files


def gist_file(f):
    if not f.get("truncated") and f.get("content") is not None:
        return f["content"]
    url = f.get("raw_url") or ""
    if not url.startswith("https://gist.githubusercontent.com/"):
        raise ValueError("gist raro")
    return req("GET", url, raw=True, auth=False).decode("ascii", "replace")


def release():
    try:
        return req("GET", API + "/repos/" + REPO + "/releases/tags/partidas")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    return req("POST", API + "/repos/" + REPO + "/releases", {"tag_name": "partidas", "name": "Partidas",
        "body": "Partidas publicadas por los jugadores desde Proyecto Vice (las apunta partidas.json).", "prerelease": True})


def subir(rel, name, data, ctype):
    for a in rel.get("assets", []):
        if a["name"] == name:
            req("DELETE", API + "/repos/" + REPO + "/releases/assets/" + str(a["id"]))
    url = "https://uploads.github.com/repos/" + REPO + "/releases/" + str(rel["id"]) + "/assets?name=" + name
    return req("POST", url, data, ctype)["browser_download_url"]


def borrar_asset(name):
    try:
        rel = req("GET", API + "/repos/" + REPO + "/releases/tags/partidas")
    except urllib.error.HTTPError:
        return
    for a in rel.get("assets", []):
        if a["name"] == name:
            req("DELETE", API + "/repos/" + REPO + "/releases/assets/" + str(a["id"]))


def lista(cambio, msg, todo=False):
    url = API + "/repos/" + REPO + "/contents/partidas.json"
    for intento in range(5):
        sha = None
        try:
            cur = req("GET", url)
            sha = cur["sha"]
            d = json.loads(base64.b64decode(cur["content"]).decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            d = {"partidas": []}
        d.setdefault("partidas", [])
        cambio(d if todo else d["partidas"])
        body = {"message": msg, "content": base64.b64encode(json.dumps(d, ensure_ascii=False, indent=1).encode("utf-8")).decode()}
        if sha:
            body["sha"] = sha
        try:
            req("PUT", url, body)
            return
        except urllib.error.HTTPError as e:
            if e.code not in (409, 422) or intento == 4:
                raise
            time.sleep(2)


def comentar(n, txt):
    req("POST", API + "/repos/" + REPO + "/issues/" + str(n) + "/comments", {"body": txt})


def cerrar(n, ok):
    req("PATCH", API + "/repos/" + REPO + "/issues/" + str(n), {"state": "closed", "state_reason": "completed" if ok else "not_planned"})
    try:
        req("PUT", API + "/repos/" + REPO + "/issues/" + str(n) + "/lock", {"lock_reason": "resolved"})
    except urllib.error.HTTPError:
        pass


def gist_de(texto):
    m = re.search(r'"gist"\s*:\s*"([0-9a-f]{20,40})"', texto or "")
    if not m:
        raise ValueError("no encuentro el gist de la partida")
    return m.group(1)


def preparar(nombre, autor, gid):
    """Comprueba el gist del jugador y sube la partida y la foto. Devuelve la entrada de partidas.json (sin id)."""
    try:
        g = req("GET", API + "/gists/" + gid)
    except urllib.error.HTTPError as e:
        # El token de Actions no puede leer gists (403): los gists publicos se leen sin token.
        if e.code not in (401, 403):
            raise
        g = req("GET", API + "/gists/" + gid, auth=False)
    if (g.get("owner") or {}).get("login", "").lower() != autor.lower():
        raise ValueError("el gist no es de quien publica")
    files = g.get("files") or {}
    if "partida.zip.b64" not in files:
        raise ValueError("el gist no tiene la partida")
    zb = base64.b64decode(gist_file(files["partida.zip.b64"]), validate=False)
    slot, pf = validar_zip(zb)
    mision, pct, fecha, auto = cabecera(pf["1"])
    foto = None
    if "foto.jpg.b64" in files:
        fb = base64.b64decode(gist_file(files["foto.jpg.b64"]), validate=False)
        if fb[:3] == b"\xff\xd8\xff" and len(fb) <= MAXFOTO:
            foto = fb
    rel = release()
    zurl = subir(rel, "partida-%s.zip" % nombre, zb, "application/zip")
    furl = subir(rel, "foto-%s.jpg" % nombre, foto, "image/jpeg") if foto else None
    return {"mision": mision, "pct": pct, "fecha": fecha, "auto": auto, "autor": autor,
            "slot": slot, "zip": zurl, "sha": hashlib.sha256(zb).hexdigest(), "tam": len(zb), "foto": furl,
            "publicada": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def publicar(issue):
    n = issue["number"]
    autor = issue["user"]["login"]
    e = preparar(str(n), autor, gist_de(issue.get("body")))
    e["id"] = "p%d" % n
    e["issue"] = n
    mision, pct = e["mision"], e["pct"]

    def poner(l):
        l[:] = [x for x in l if x.get("id") != e["id"]]
        l.append(e)
    lista(poner, "Partida %d: %s (%d %%) de %s" % (n, mision, pct, autor))
    comentar(n, "✔ Publicada: **%s** (%d %% de la historia). Ya sale en el apartado PARTIDAS del launcher, en «Para todos»." % (mision, pct))
    cerrar(n, True)


def moderar(ev):
    if (ev.get("sender") or {}).get("login", "").lower() != OWNER:
        return
    lab = (ev.get("label") or {}).get("name", "").lower()
    n = ev["issue"]["number"]
    pid = "p%d" % n
    if lab == "oculta":
        oc = ev["action"] == "labeled"

        def f(l):
            for x in l:
                if x.get("id") == pid:
                    x["oculta"] = oc
        lista(f, "Partida %d: %s" % (n, "oculta" if oc else "visible"))
    elif lab == "borrar" and ev["action"] == "labeled":
        lista(lambda l: l.__setitem__(slice(None), [x for x in l if x.get("id") != pid]), "Partida %d: borrada" % n)
        borrar_asset("partida-%d.zip" % n)
        borrar_asset("foto-%d.jpg" % n)


def buzon_id():
    try:
        c = req("GET", API + "/repos/" + REPO + "/contents/motores.json")
        cfg = json.loads(base64.b64decode(c["content"]).decode("utf-8")).get("config") or {}
        b = str(cfg.get("partidasBuzon") or "")
        return b if re.match(r"^[0-9a-f]{20,40}$", b) else None
    except Exception as ex:
        print("sin motores.json:", repr(ex))
        return None


def comentarios(bid):
    out, page = [], 1
    while page <= 20:
        url = API + "/gists/" + bid + "/comments?per_page=100&page=%d" % page
        try:
            r = req("GET", url)
        except urllib.error.HTTPError as e:
            if e.code not in (401, 403):
                raise
            r = req("GET", url, auth=False)
        if not r:
            break
        out.extend(r)
        if len(r) < 100:
            break
        page += 1
    return out


def buzon():
    bid = buzon_id()
    if not bid:
        print("sin buzon configurado")
        return
    cur = req("GET", API + "/repos/" + REPO + "/contents/partidas.json")
    dat = json.loads(base64.b64decode(cur["content"]).decode("utf-8"))
    hechos = set(str(x) for x in (dat.get("buzon_hechos") or []))
    # Boton del Admin (REINTENTAR=1): vuelve a mirar todas las que no estan en la lista (p. ej. las rechazadas por un fallo).
    if os.environ.get("REINTENTAR") == "1":
        hechos = set(str(x.get("comentario")) for x in dat.get("partidas", []) if x.get("comentario"))
    nuevos = [c for c in comentarios(bid) if str(c.get("id")) not in hechos][:20]
    for c in nuevos:
        cid = str(c["id"])
        autor = (c.get("user") or {}).get("login") or ""
        e = None
        try:
            if not autor:
                raise ValueError("comentario sin autor")
            e = preparar("b" + cid, autor, gist_de(c.get("body")))
            e["id"] = "b" + cid
            e["comentario"] = int(cid)
            print("publicada:", e["mision"], e["pct"], autor)
        except Exception as ex:
            print("rechazada", cid, autor, repr(ex))

        def f(d, e=e, cid=cid):
            if e is not None:
                d["partidas"][:] = [x for x in d["partidas"] if x.get("id") != e["id"]]
                d["partidas"].append(e)
            h = [str(x) for x in (d.get("buzon_hechos") or []) if str(x) != cid]
            h.append(cid)
            d["buzon_hechos"] = h[-5000:]
        lista(f, ("Partida %s: %s (%d %%) de %s" % (e["id"], e["mision"], e["pct"], autor)) if e else ("Buzon: comentario %s rechazado" % cid), todo=True)


def main():
    if os.environ.get("GITHUB_EVENT_NAME") in ("schedule", "workflow_dispatch"):
        buzon()
        return
    ev = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))
    issue = ev.get("issue") or {}
    if not (issue.get("title") or "").startswith("[partida]"):
        return
    if ev.get("action") == "opened":
        try:
            publicar(issue)
        except Exception as ex:
            print("rechazada:", repr(ex))
            msg = str(ex) if isinstance(ex, ValueError) else "error al procesarla"
            try:
                comentar(issue["number"], "✖ No se ha podido publicar esta partida: " + msg + ". Vuelve a intentarlo desde el launcher.")
                cerrar(issue["number"], False)
            except Exception as ex2:
                print("no se pudo comentar:", repr(ex2))
            sys.exit(1)
    elif ev.get("action") in ("labeled", "unlabeled"):
        moderar(ev)


if __name__ == "__main__":
    main()
