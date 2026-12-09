# Partidas publicadas desde Proyecto Vice.
# Cada jugador publica con su cuenta de GitHub: un gist publico con la partida (partida.zip.b64, partida.json y
# foto.jpg.b64) y una incidencia "[partida] ..." con {"gist": "<id>"}. Esta tarea comprueba que el gist es de quien
# abre la incidencia, que el zip es una partida (SARCnnnn~<hash>/v<n>/{0,1,manifest}) y que la foto es un JPEG,
# saca mision, porcentaje y fecha de la cabecera de la partida (no se fia de lo que diga el jugador), sube la partida
# y la foto a la release "partidas" y la apunta en partidas.json. Despues comenta, cierra y bloquea la incidencia.
# Solo el dueno del repositorio puede moderar: etiqueta "oculta" (se oculta; al quitarla vuelve) y "borrar" (se
# quita de la lista y se borran sus archivos). Nada de la incidencia pasa por el shell: todo se lee aqui del evento.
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


def lista(cambio, msg):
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
        cambio(d["partidas"])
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


def publicar(issue):
    n = issue["number"]
    autor = issue["user"]["login"]
    m = re.search(r'"gist"\s*:\s*"([0-9a-f]{20,40})"', issue.get("body") or "")
    if not m:
        raise ValueError("no encuentro el gist de la partida")
    g = req("GET", API + "/gists/" + m.group(1))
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
    zurl = subir(rel, "partida-%d.zip" % n, zb, "application/zip")
    furl = subir(rel, "foto-%d.jpg" % n, foto, "image/jpeg") if foto else None
    e = {"id": "p%d" % n, "issue": n, "mision": mision, "pct": pct, "fecha": fecha, "auto": auto, "autor": autor,
         "slot": slot, "zip": zurl, "sha": hashlib.sha256(zb).hexdigest(), "tam": len(zb), "foto": furl,
         "publicada": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}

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


def main():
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
