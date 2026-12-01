#!/usr/bin/env python3
"""
Módulo: Blogs hondureños de metal y rock (metalhonduras y honduraspaisdelrock)
Entrada: feeds JSON públicos de Blogger
Salida: data/blogs_honduras.json (catálogo de cada post) y los discos en el destino de descarga

Pasos:
  1. Pagina el feed de cada blog hasta que una página viene sin `entry`.
  2. Convierte cada entrada en un release (banda, álbum, año, tipo, links de Mediafire) y decide
     si se baja o se omite, con el motivo.
  3. Saca lo que ya se bajó, lo repetido entre los dos blogs, lo ya publicado, lo que ya está en
     la cola y las bandas de la lista negra de click-auto-editor.
  4. Escribe el catálogo y baja lo que quedó con `procesar_release` (descarga, extrae, organiza).
"""

import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from collections import Counter, namedtuple
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests

from modules import descargar_y_organizar as descarga
from modules import extraer_links
from modules.logger import setup_logger
from modules.utils import delay_con_jitter

logger = setup_logger(__name__)

# =============================================================================
# Configuración
# =============================================================================

BLOGS = {
    "metalhonduras": "https://metalhonduras.blogspot.com",
    "honduraspaisdelrock": "https://honduraspaisdelrock.blogspot.com",
}
CATALOGO_FILE = "data/blogs_honduras.json"

# Blogger devuelve como mucho 150 entradas por petición, aunque se pidan más
MAX_POR_PAGINA = 150
MAX_PAGINAS = 100
USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# Pausa entre peticiones a Mediafire (con jitter de ±30%: nunca baja de 1 s)
PAUSA_ENTRE_DESCARGAS = 2.0

ANIO_MINIMO = 1960
ANIO_MAXIMO = max(2026, time.localtime().tm_year)

DESCARGAR = "descargar"
OMITIDO = "omitido"

MOTIVO_COMPILACION = "compilación (varias bandas)"
MOTIVO_SIN_SEPARADOR = "título sin ' - ' (no es Banda - Álbum)"
MOTIVO_SIN_MEDIAFIRE = "sin link de Mediafire"
MOTIVO_SIN_ROCK = "todos los géneros son no rock"
MOTIVO_LINKS_AMBIGUOS = "varios links que no son partes de un mismo disco"
MOTIVO_DUPLICADO = "misma banda y álbum que otro post"
MOTIVO_YA_DESCARGADO = "ya descargado (data/descargados.txt)"
MOTIVO_FALLIDO_ANTES = "link fallido antes (data/fallidos_bandas.txt)"
MOTIVO_PUBLICADO = "ya publicado en el canal"
MOTIVO_EN_COLA = "ya está en la cola de click-auto-editor"
MOTIVO_BANDA_BLOQUEADA = "banda en la lista negra de click-auto-editor"

# Lo que procesar_release contesta cuando no tuvo que bajar nada
MENSAJES_OMITIDOS = ("Ya existe", "Ya descargado", "Fallido previo")
# Fallos que se arreglan solos: no se anotan en fallidos_bandas.txt
FALLOS_TRANSITORIOS = ("descarga parcial", "temporalmente caído", "mega pendiente")

GENEROS_ROCK = ("rock", "metal", "punk", "grunge", "hardcore", "core", "thrash", "death", "black", "doom",
                "gothic", "goth", "progresivo", "psicodelico", "alternativo", "speed", "heavy", "stoner",
                "sludge", "grind")
GENEROS_NO_ROCK = ("jazz", "trova", "folk", "reggae", "ska", "latina", "latin", "funk", "pop", "cumbia",
                   "balada", "bolero", "hip hop", "rap", "electronica", "blues")
PALABRAS_COMPILACION = ("recopilacion", "recopilatorio", "copilado", "compilado", "compilation", "compilacion")

Titulo = namedtuple("Titulo", "banda album anio tipo")

TIPOS_POR_MARCA = {"demo": "Demo", "demos": "Demo", "ep": "EP", "single": "Single", "singles": "Single",
                   "split": "Split"}
_MARCAS = r"demos?|ep|singles?|split"
RE_ANIO_ENTRE = re.compile(r"[\(\[]\s*(\d{4})\s*[\)\]]")
RE_MARCA_ENTRE = re.compile(rf"[\(\[]\s*({_MARCAS})\s*(\d{{4}})?\s*[\)\]]", re.IGNORECASE)
RE_ANIO_FINAL = re.compile(r"(?:^|[\s,;-])(\d{4})\s*$")
RE_MARCA_FINAL = re.compile(rf"(?:^|[\s,;-])({_MARCAS})\s*$", re.IGNORECASE)
RE_ANIO_INICIAL = re.compile(r"^(\d{4})\s*[-–]\s*(?=\S)")
RE_MARCA_INICIAL = re.compile(r"^(demos?|ep)\b", re.IGNORECASE)
# "Blasfemia (Hnd)": el país no es parte del nombre de la banda (y rompería la lista negra y los duplicados)
# "Desmembramiento- Muertos Caminantes": un guion con espacio de un solo lado también separa;
# sin espacios ("Anti-Cristo") es parte del nombre.
RE_SEPARADOR_PEGADO = re.compile(r"\s+-\s*|\s*-\s+")
# Formatos de audio que trae un disco bajado y los tags donde puede estar su año.
EXTENSIONES_AUDIO = (".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wma", ".aac", ".wav", ".ape", ".wv")
TAGS_DE_ANIO = ("date", "year", "originaldate", "original_year", "tdor", "tdrc", "tyer")
RE_ANIO_EN_TAG = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
# Las imágenes de Blogger llevan su tamaño en la URL (".../s320/x.jpg" o "...=s320"): se pide la grande.
RE_TAMANO_BLOGGER = re.compile(r"/[sw]\d+(?:-[a-z0-9-]*)?/(?=[^/]+$)|=[sw]\d+(?:-[a-z0-9-]*)?$")
EXTENSIONES_IMAGEN = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")
TIPOS_DE_IMAGEN = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}
TAMANO_MINIMO_PORTADA = 5 * 1024
RE_PAIS_EN_BANDA = re.compile(r"\s*\((?:hnd|hn|honduras)\)\s*$", re.IGNORECASE)
RE_CONECTOR_FINAL = re.compile(r"\s+(?:y|e|and|&|\+)\s*$", re.IGNORECASE)
RE_RANGO_DE_ANIOS = re.compile(r"(?:19|20)\d\d\s*(?:-|–|al|a|y)\s*$", re.IGNORECASE)
# "Discos 2022", "Metal 2021 (Singles)", "Metal 2020", "Canciones 2018": un año de música de varias bandas
RE_COLECCION = re.compile(r"^(?:discos?|metal|canciones|singles?|covers?)\s+(?:honduras\s+)?(?:19|20)\d\d\b")
# El año del disco dicho en el texto; "formada en el año de 1996" no cuenta
RE_ANIO_LANZADO = re.compile(
    r"\b(?:lanzad[oa]|publicad[oa])\s+en\s+(?:el\s+)?(?:a[nñ]o\s+)?(?:de\s+)?((?:19|20)\d\d)\b", re.IGNORECASE)
RE_PASSWORD = re.compile(r"\b(?:pass(?:word)?|contrase[nñ]a|senha)\b[^:\n]{0,40}:\s*([^\s<]+)", re.IGNORECASE)
RE_PARTE = re.compile(
    r"\b(?:parte|part|pt)\s*(?:\d+|[ivx]+)\b"
    r"|\b(?:primera|segunda|tercera|cuarta|quinta)\s+parte\b"
    r"|\b(?:cd|disco|disc)\s*\d+\b")


# =============================================================================
# Texto
# =============================================================================

def normalizar_espacios(texto):
    """Espacios repetidos, saltos y no-break space pasan a un solo espacio."""
    return " ".join((texto or "").split())


def _sin_acentos(texto):
    descompuesto = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in descompuesto if not unicodedata.combining(c))


def _clave_de_nombre(texto):
    """Sin mayúsculas, acentos ni signos: dos títulos que solo difieren en eso son el mismo."""
    return "".join(c for c in _sin_acentos(texto).casefold() if c.isalnum())


class _AnalizadorHtml(HTMLParser):
    """Saca de un post de Blogger el texto plano y los links con su texto."""

    _SALTOS = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.enlaces = []
        self.imagenes = []
        self._trozos = []
        self._href = None
        self._texto_enlace = []
        self._ignorando = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._ignorando += 1
        elif tag == "a":
            self._href = dict(attrs).get("href")
            self._texto_enlace = []
        elif tag == "img" and dict(attrs).get("src"):
            self.imagenes.append(dict(attrs)["src"].strip())
        elif tag in self._SALTOS:
            self._trozos.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._ignorando = max(0, self._ignorando - 1)
        elif tag == "a" and self._href is not None:
            self.enlaces.append((self._href.strip(), normalizar_espacios("".join(self._texto_enlace))))
            self._href = None
        elif tag in self._SALTOS:
            self._trozos.append("\n")

    def handle_data(self, data):
        if self._ignorando:
            return
        self._trozos.append(data)
        if self._href is not None:
            self._texto_enlace.append(data)

    def texto(self):
        lineas = (normalizar_espacios(linea) for linea in "".join(self._trozos).split("\n"))
        return "\n".join(linea for linea in lineas if linea)


# =============================================================================
# Feed
# =============================================================================

def url_feed(blog, inicio):
    return f"{BLOGS[blog]}/feeds/posts/default?alt=json&max-results={MAX_POR_PAGINA}&start-index={inicio}"


def _obtener_json(url, intentos=3):
    """GET del feed con User-Agent de navegador; reintenta ante un corte de red o un 5xx."""
    ultimo = None
    for n in range(intentos):
        try:
            respuesta = requests.get(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                                     timeout=(10, 60))
            respuesta.raise_for_status()
            return respuesta.json()
        except (requests.RequestException, ValueError) as exc:
            ultimo = exc
            time.sleep(5 * (n + 1))
    raise ConnectionError(f"No se pudo leer el feed {url}: {type(ultimo).__name__}: {ultimo}")


def descargar_entradas(blog, obtener_json=None, pausa=None):
    """Todas las entradas del feed de un blog: pide páginas hasta que una viene sin `entry`."""
    obtener_json = obtener_json or _obtener_json
    pausa = pausa or pausar
    entradas = []
    inicio = 1
    for _ in range(MAX_PAGINAS):
        pagina = obtener_json(url_feed(blog, inicio)).get("feed", {}).get("entry") or []
        if not pagina:
            break
        entradas.extend(pagina)
        # sigue desde donde quedó: si Blogger bajara su tope, no se salta ninguna entrada
        inicio += len(pagina)
        pausa()
    return entradas


def pausar():
    """Pausa entre peticiones: con jitter entre 1.4 y 2.6 s, nunca menos de 1 s."""
    delay_con_jitter(PAUSA_ENTRE_DESCARGAS)


# =============================================================================
# Título -> banda, álbum, año, tipo
# =============================================================================

def _anio_valido(texto):
    return texto.isdigit() and ANIO_MINIMO <= int(texto) <= ANIO_MAXIMO


def _quedan_letras(texto):
    return any(c.isalpha() for c in texto)


def _limpiar_album(album):
    """Saca del nombre del álbum el año y el marcador de tipo; devuelve (álbum, año, tipo)."""
    anio, tipo = "", ""
    album = normalizar_espacios(album)
    for _ in range(8):
        album = album.strip(" -–,:;")
        encontrado = RE_ANIO_ENTRE.search(album)
        if encontrado and not anio and _anio_valido(encontrado.group(1)):
            anio = encontrado.group(1)
            album = normalizar_espacios(album[:encontrado.start()] + " " + album[encontrado.end():])
            continue
        encontrado = RE_MARCA_ENTRE.search(album)
        if encontrado and not tipo:
            tipo = TIPOS_POR_MARCA[encontrado.group(1).lower()]
            if encontrado.group(2) and not anio and _anio_valido(encontrado.group(2)):
                anio = encontrado.group(2)
            album = normalizar_espacios(album[:encontrado.start()] + " " + album[encontrado.end():])
            continue
        encontrado = RE_ANIO_INICIAL.match(album)
        if encontrado and not anio and _anio_valido(encontrado.group(1)):
            anio = encontrado.group(1)  # "Orins - 2007 - Prisionero"
            album = album[encontrado.end():]
            continue
        encontrado = RE_ANIO_FINAL.search(album)
        if encontrado and not anio and _anio_valido(encontrado.group(1)):
            antes = album[:encontrado.start()]
            # "Canciones 2011 al 2013" es un rango, y un álbum que es solo un año se queda con él
            if _quedan_letras(antes) and not RE_RANGO_DE_ANIOS.search(antes):
                anio = encontrado.group(1)
                album = antes
                continue
        encontrado = RE_MARCA_FINAL.search(album)
        if encontrado and not tipo:
            tipo = TIPOS_POR_MARCA[encontrado.group(1).lower()]
            antes = album[:encontrado.start()]
            if not _quedan_letras(antes):
                break  # el álbum es solo la marca ("Singles"): se queda con ese nombre
            album = antes
            continue
        encontrado = RE_CONECTOR_FINAL.search(album)
        if encontrado and (anio or tipo):
            album = album[:encontrado.start()]
            continue
        break
    inicial = RE_MARCA_INICIAL.match(album)
    if inicial and not tipo:
        tipo = TIPOS_POR_MARCA[inicial.group(1).lower()]  # "Demo I", "EP Desde las Cenizas": el nombre se queda
    return album.strip(" -–,:;"), anio, tipo


def parsear_titulo(titulo):
    """"Banda - Álbum (2014)" -> Titulo(banda, album, anio, tipo); None si el título no es de ese formato."""
    titulo = normalizar_espacios(html.unescape(titulo or ""))
    if " - " in titulo:
        banda, album = (parte.strip() for parte in titulo.split(" - ", 1))
    elif RE_SEPARADOR_PEGADO.search(titulo):
        banda, album = (parte.strip() for parte in RE_SEPARADOR_PEGADO.split(titulo, maxsplit=1))
    else:
        return None
    banda = RE_PAIS_EN_BANDA.sub("", banda)
    album, anio, tipo = _limpiar_album(album)
    if not banda or not album:
        return None
    return Titulo(banda, album, anio, tipo or "Album")


def es_compilacion(titulo, banda, etiquetas):
    """Recopilaciones y años enteros de música ("Metal 2021"): varias bandas, no un disco."""
    todo = [titulo, *etiquetas]
    if any(palabra in _sin_acentos(texto).lower() for texto in todo for palabra in PALABRAS_COMPILACION):
        return True
    return bool(RE_COLECCION.match(_sin_acentos(banda or titulo).lower()))


def _anio_del_texto(texto):
    encontrado = RE_ANIO_LANZADO.search(texto)
    return encontrado.group(1) if encontrado and _anio_valido(encontrado.group(1)) else ""


# =============================================================================
# Géneros
# =============================================================================

def clasificar_etiqueta(etiqueta):
    """"rock" o "no_rock" si la etiqueta es un género; None si es un nombre de banda, "conciertos"…"""
    texto = _sin_acentos(etiqueta).lower().strip().lstrip("*-").strip()
    if any(genero in texto for genero in GENEROS_ROCK):
        return "rock"
    if any(genero in texto for genero in GENEROS_NO_ROCK):
        return "no_rock"
    return None


def solo_generos_no_rock(etiquetas):
    clases = [clasificar_etiqueta(etiqueta) for etiqueta in etiquetas]
    clases = [clase for clase in clases if clase]
    return bool(clases) and "rock" not in clases


# =============================================================================
# Links de Mediafire
# =============================================================================

def _es_mediafire(url):
    host = urlparse(url).netloc.lower()
    return host == "mediafire.com" or host.endswith(".mediafire.com")


def clave_mediafire(url):
    """El id del archivo: es el mismo en /file/ID/…, /download/ID/…, /?ID y download.php?ID."""
    partes = urlparse(url.strip())
    segmentos = [s for s in partes.path.split("/") if s]
    if len(segmentos) > 1 and segmentos[0].lower() in ("file", "file_premium", "download", "view"):
        return segmentos[1].lower()
    if partes.query and "=" not in partes.query:
        return partes.query.lower()
    return url.strip().lower()


def _buscar_password(texto):
    encontrado = RE_PASSWORD.search(texto)
    return encontrado.group(1).strip(".,;") if encontrado else ""


def _links_mediafire(enlaces, password):
    """Los links de Mediafire del post sin repetir el mismo archivo."""
    vistos, links = set(), []
    for url, texto in enlaces:
        if not _es_mediafire(url) or clave_mediafire(url) in vistos:
            continue
        vistos.add(clave_mediafire(url))
        links.append({"url": url, "password": password, "texto": texto})
    return links


def _parece_parte(link):
    """El texto del link o el nombre del archivo dicen "parte 2", "primera parte", "cd 1"…"""
    ruta = unquote(unquote(urlparse(link["url"]).path))
    crudo = _sin_acentos(f"{link.get('texto', '')} {ruta}").lower()
    return bool(RE_PARTE.search(re.sub(r"[_+.,\-/]+", " ", crudo)))


def son_partes(links):
    """Varios links y todos son partes de un mismo disco (si no, no se sabe qué son)."""
    return len(links) > 1 and all(_parece_parte(link) for link in links)


# =============================================================================
# Entrada del feed -> release del catálogo
# =============================================================================

def _motivo_de_omision(titulo, parseado, etiquetas, links, partes):
    if es_compilacion(titulo, parseado.banda if parseado else "", etiquetas):
        return MOTIVO_COMPILACION
    if parseado is None:
        return MOTIVO_SIN_SEPARADOR
    if not links:
        return MOTIVO_SIN_MEDIAFIRE
    if solo_generos_no_rock(etiquetas):
        return MOTIVO_SIN_ROCK
    if len(links) > 1 and not partes:
        return MOTIVO_LINKS_AMBIGUOS
    return ""


def _en_tamano_grande(url):
    """La URL de una imagen de Blogger pidiendo hasta 1600 px; otras URLs quedan como están."""
    if "blogger.googleusercontent.com" not in url and "bp.blogspot.com" not in url:
        return url
    return RE_TAMANO_BLOGGER.sub(lambda m: "/s1600/" if m.group(0).startswith("/") else "=s1600", url, count=1)


def parsear_entrada(blog, entrada):
    """Una entrada del feed JSON -> el release del catálogo, con su decisión y su motivo."""
    titulo = normalizar_espacios(html.unescape(entrada.get("title", {}).get("$t", "")))
    etiquetas = [categoria.get("term", "") for categoria in entrada.get("category", [])]
    analizador = _AnalizadorHtml()
    analizador.feed(entrada.get("content", {}).get("$t", ""))
    analizador.close()
    texto = analizador.texto()
    links = _links_mediafire(analizador.enlaces, _buscar_password(texto))
    partes = son_partes(links)
    parseado = parsear_titulo(titulo)
    anio = (parseado.anio or _anio_del_texto(texto)) if parseado else ""
    motivo = _motivo_de_omision(titulo, parseado, etiquetas, links, partes)
    url_post = next((l.get("href", "") for l in entrada.get("link", []) if l.get("rel") == "alternate"), "")
    imagen = _en_tamano_grande(analizador.imagenes[0]) if analizador.imagenes else ""
    return {
        "post_id": f"blogger:{blog}:{entrada['id']['$t']}",
        "blog": blog,
        "titulo": titulo,
        "url_post": url_post,
        "publicado": entrada.get("published", {}).get("$t", ""),
        "band": parseado.banda if parseado else "",
        "album": parseado.album if parseado else "",
        "year": anio,
        "type": parseado.tipo if parseado else "",
        "etiquetas": etiquetas,
        "download_links": links,
        "links_son_partes": partes,
        "texto": texto,
        "imagen": imagen,
        "decision": OMITIDO if motivo else DESCARGAR,
        "motivo": motivo,
    }


# =============================================================================
# Lo que ya se tiene
# =============================================================================

def _omitir(registro, motivo):
    registro["decision"] = OMITIDO
    registro["motivo"] = motivo


def marcar_duplicados(registros):
    """El mismo disco en los dos blogs (o en dos posts) se baja una vez: gana el primero."""
    vistos = set()
    for registro in registros:
        if registro["decision"] != DESCARGAR:
            continue
        clave = (_clave_de_nombre(registro["band"]), _clave_de_nombre(registro["album"]))
        if clave in vistos:
            _omitir(registro, MOTIVO_DUPLICADO)
        vistos.add(clave)


def marcar_ya_descargados(registros, descargados, fallidos):
    """Omite lo que ya está en descargados.txt y lo que quedó en fallidos_bandas.txt."""
    for registro in registros:
        if registro["decision"] != DESCARGAR:
            continue
        if descarga.release_ya_descargado(registro, descargados):
            _omitir(registro, MOTIVO_YA_DESCARGADO)
        elif registro["post_id"] in fallidos:
            _omitir(registro, MOTIVO_FALLIDO_ANTES)


def aplicar_filtros_del_canal(registros, verbose=True):
    """Omite lo ya publicado, lo que ya está en la cola y las bandas de la lista negra.

    Usa los mismos pasos que extraer_links.run (en ese orden), con el código de click-auto-editor.
    """
    candidatos = [r for r in registros if r["decision"] == DESCARGAR]
    for filtro, motivo in ((extraer_links.sacar_publicados, MOTIVO_PUBLICADO),
                           (extraer_links.sacar_en_cola, MOTIVO_EN_COLA),
                           (extraer_links.sacar_bandas_bloqueadas, MOTIVO_BANDA_BLOQUEADA)):
        quedan = filtro(candidatos, verbose=verbose)
        ids = {r["post_id"] for r in quedan}
        for registro in candidatos:
            if registro["post_id"] not in ids:
                _omitir(registro, motivo)
        candidatos = quedan


# =============================================================================
# Catálogo
# =============================================================================

def guardar_catalogo(registros, ruta, blogs_raspados):
    """Escribe el catálogo: reemplaza los posts de los blogs raspados y deja los de los otros."""
    ruta = Path(ruta)
    previos = []
    if ruta.exists():
        try:
            previos = json.loads(ruta.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            logger.warning(f"El catálogo anterior no se pudo leer ({type(exc).__name__}); se rehace")
    todos = [r for r in previos if r.get("blog") not in blogs_raspados] + registros
    ruta.parent.mkdir(parents=True, exist_ok=True)
    temporal = ruta.with_name(ruta.name + ".tmp")
    temporal.write_text(json.dumps(todos, indent=2, ensure_ascii=False), encoding="utf-8")
    temporal.replace(ruta)
    return todos


def _mostrar_resumen_catalogo(registros):
    bajar = sum(1 for r in registros if r["decision"] == DESCARGAR)
    logger.info(f"📋 {len(registros)} posts en el catálogo: {bajar} para descargar, {len(registros) - bajar} omitidos")
    motivos = Counter(r["motivo"] for r in registros if r["decision"] == OMITIDO)
    for motivo, cantidad in motivos.most_common():
        logger.info(f"   └─ {cantidad:4d} {motivo}")


# =============================================================================
# Descarga
# =============================================================================

def _nombre_libre(ruta):
    """La ruta, o la misma con " (2)", " (3)"… antes de la extensión si ya existe."""
    candidata, n = ruta, 2
    while candidata.exists():
        candidata = ruta.with_name(f"{ruta.stem} ({n}){ruta.suffix}")
        n += 1
    return candidata


def _mover_contenido(origen, destino):
    """Mueve lo de `origen` a `destino` sin pisar nada: un nombre repetido recibe un " (2)"."""
    destino.mkdir(exist_ok=True)
    for hijo in sorted(origen.iterdir()):
        shutil.move(str(hijo), str(_nombre_libre(destino / hijo.name)))


def _bajar_por_partes(release, destino_base, temp_dir, pausa):
    """Baja cada parte con procesar_release a una carpeta de paso y las une en una sola carpeta del release.

    procesar_release toma los links de un release como alternativas (se queda con el primero que
    funciona), así que se le da una parte por vez. Si una parte falla no queda nada en el destino.
    """
    nombre = descarga.generar_nombre_carpeta(release)
    destino_final = Path(destino_base) / nombre
    if destino_final.exists():
        return True, "Ya existe", None
    os.makedirs(temp_dir, exist_ok=True)
    paso = Path(tempfile.mkdtemp(dir=temp_dir))
    try:
        links = release["download_links"]
        carpetas, total = [], 0
        for n, link in enumerate(links, 1):
            if n > 1:
                pausa()
            logger.info(f"📦 Parte {n}/{len(links)}")
            destino_parte = paso / f"parte_{n}"
            destino_parte.mkdir()
            exito, mensaje, info = descarga.procesar_release(
                {**release, "download_links": [link]}, str(destino_parte), temp_dir, True, None, None, False)
            if not exito:
                return False, f"Parte {n}/{len(links)}: {mensaje}", None
            carpetas.append(destino_parte / nombre)
            total += (info or {}).get("bytes", 0) or 0
        unido = paso / "unido"
        for carpeta in carpetas:
            _mover_contenido(carpeta, unido)
        try:
            shutil.move(str(unido), str(destino_final))
        except OSError as exc:
            shutil.rmtree(destino_final, ignore_errors=True)
            return False, f"No se pudo mover el release al destino ({type(exc).__name__}: {exc})", None
        return True, "OK", {"post_id": release["post_id"], "band": release["band"],
                            "album": release["album"], "bytes": total}
    except OSError as exc:
        return False, f"No se pudieron unir las partes ({type(exc).__name__}: {exc})", None
    finally:
        shutil.rmtree(paso, ignore_errors=True)


def bajar_release(release, destino_base, temp_dir, descargados, fallidos, pausa):
    """Baja un release: un link va directo a procesar_release, varios que son partes se unen."""
    if release.get("links_son_partes") and len(release["download_links"]) > 1:
        return _bajar_por_partes(release, destino_base, temp_dir, pausa)
    return descarga.procesar_release(release, destino_base, temp_dir, True, descargados, fallidos, False)


def _anotar_fallo(release, mensaje, fallidos, archivo_fallidos):
    """Anota el fallo en fallidos_bandas.txt como lo hace descargar_y_organizar.run."""
    if any(transitorio in mensaje.lower() for transitorio in FALLOS_TRANSITORIOS):
        return
    descarga.guardar_fallido(release, fallidos, fallidos_file=archivo_fallidos, motivo=mensaje,
                             permanente="definitivo" in mensaje.lower())


def _tags_con_ffprobe(archivo):
    """Los tags del contenedor y de los streams de un audio ({} si ffprobe no lo puede leer)."""
    try:
        salida = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format_tags:stream_tags", "-of", "json", str(archivo)],
            check=True, capture_output=True, text=True, timeout=30).stdout
        datos = json.loads(salida)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, json.JSONDecodeError):
        return {}
    tags = {}
    for stream in datos.get("streams", []):
        tags.update(stream.get("tags") or {})
    tags.update(datos.get("format", {}).get("tags") or {})
    return tags


def anio_de_los_tags(carpeta, leer_tags=_tags_con_ffprobe):
    """El año que trae la mayoría de los temas de la carpeta en sus tags; "" si ninguno trae uno válido."""
    votos = Counter()
    for archivo in sorted(Path(carpeta).rglob("*")):
        if archivo.suffix.lower() not in EXTENSIONES_AUDIO or not archivo.is_file():
            continue
        tags = {str(clave).lower(): str(valor) for clave, valor in leer_tags(archivo).items()}
        for clave in TAGS_DE_ANIO:
            encontrado = RE_ANIO_EN_TAG.search(tags.get(clave, ""))
            if encontrado and _anio_valido(encontrado.group(1)):
                votos[encontrado.group(1)] += 1
                break
    return votos.most_common(1)[0][0] if votos else ""


def _bajar_imagen_con_requests(url):
    """(bytes, extensión) de una imagen, o None si no se pudo bajar o no es una imagen."""
    try:
        respuesta = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
        respuesta.raise_for_status()
    except requests.RequestException as exc:
        logger.warning(f"No se pudo bajar la imagen del post ({type(exc).__name__})")
        return None
    tipo = respuesta.headers.get("Content-Type", "").split(";")[0].strip().lower()
    if tipo not in TIPOS_DE_IMAGEN or len(respuesta.content) < TAMANO_MINIMO_PORTADA:
        return None
    return respuesta.content, TIPOS_DE_IMAGEN[tipo]


def _portada_embebida_con_ffprobe(carpeta):
    """Si el primer tema de la carpeta trae una imagen embebida (el render la usa de portada)."""
    audios = sorted(a for a in Path(carpeta).rglob("*") if a.suffix.lower() in EXTENSIONES_AUDIO and a.is_file())
    if not audios:
        return False
    try:
        salida = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=codec_name",
             "-of", "csv=p=0", str(audios[0])], check=True, capture_output=True, text=True, timeout=30).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return False
    return bool(salida.strip())


def _poner_portada(carpeta, release, bajar_imagen, tiene_embebida):
    """Guarda la imagen del post como cover.* si el disco bajado no trae ninguna portada.

    Sin portada el servicio no puede mostrar el álbum en Telegram y el render no tiene qué poner.
    La embebida en el audio gana a la del post: el render la toma sola.
    """
    url = release.get("imagen")
    if not url or carpeta is None or not carpeta.is_dir():
        return
    if any(a.suffix.lower() in EXTENSIONES_IMAGEN for a in carpeta.rglob("*")) or tiene_embebida(carpeta):
        return
    imagen = bajar_imagen(url)
    if not imagen:
        logger.warning("El disco queda sin portada: la imagen del post no se pudo bajar")
        return
    contenido, extension = imagen
    (carpeta / f"cover{extension}").write_bytes(contenido)
    logger.info(f"🖼️ Portada del post guardada como cover{extension}")


def _completar_anio(release, destino_base, leer_anio):
    """Pone en el nombre de la carpeta el año de los tags de un release que no lo traía en el título.

    Sin año, `buscar` de click-auto-editor deja el álbum al final de una cola de miles (ordena por
    año) y el título del video sale sin año. Solo 34 de los 278 discos de los blogs lo traen.
    Devuelve la carpeta del release (con su nombre final), o None si no está donde se esperaba.
    """
    carpeta = Path(destino_base) / descarga.generar_nombre_carpeta(release)
    if not carpeta.is_dir():
        return None
    if release.get("year"):
        return carpeta
    anio = leer_anio(carpeta)
    if not anio:
        logger.info("Sin año en los tags: la carpeta queda sin año")
        return carpeta
    nueva = carpeta.with_name(descarga.generar_nombre_carpeta({**release, "year": anio}))
    if nueva.exists():
        logger.warning(f"Ya existe {nueva.name}: la carpeta queda sin año")
        return carpeta
    carpeta.rename(nueva)
    logger.info(f"📅 Año de los tags: {nueva.name}")
    return nueva


def descargar_registros(registros, destino_base, temp_dir, descargados, fallidos,
                        archivo_descargados, archivo_fallidos, limite=None, pausa=None, leer_anio=None,
                        bajar_imagen=None, tiene_embebida=None):
    """Baja los registros marcados para descargar; devuelve {exitosos, omitidos, fallidos, bytes}.

    `limite` es la cantidad máxima de releases que se intentan bajar (lo ya descargado no cuenta).
    `leer_anio(carpeta)` da el año de los tags para los releases que no lo traen (ffprobe);
    `bajar_imagen(url)` y `tiene_embebida(carpeta)` deciden la portada de los que no traen una.
    """
    pausa = pausa or pausar
    leer_anio = leer_anio or anio_de_los_tags
    bajar_imagen = bajar_imagen or _bajar_imagen_con_requests
    tiene_embebida = tiene_embebida or _portada_embebida_con_ffprobe
    resumen = {"exitosos": 0, "omitidos": 0, "fallidos": 0, "bytes": 0}
    pendientes = [r for r in registros if r["decision"] == DESCARGAR]
    intentados = 0
    for n, release in enumerate(pendientes, 1):
        if limite is not None and intentados >= limite:
            logger.warning(f"Límite de {limite} releases alcanzado")
            break
        if descarga.release_ya_descargado(release, descargados) or release["post_id"] in fallidos:
            resumen["omitidos"] += 1
            continue
        if intentados:
            pausa()
        logger.info(f"[{n}/{len(pendientes)}] 🎵 {release['band']} — {release['album']} ({release['post_id']})")
        exito, mensaje, info = bajar_release(release, destino_base, temp_dir, descargados, fallidos, pausa)
        if exito and mensaje in MENSAJES_OMITIDOS:
            resumen["omitidos"] += 1
            logger.info(f"⏭️ {mensaje}")
            continue
        intentados += 1
        if exito:
            carpeta = _completar_anio(release, destino_base, leer_anio)
            _poner_portada(carpeta, release, bajar_imagen, tiene_embebida)
            descarga.guardar_descargado(info["post_id"], info["band"], info["album"], archivo_descargados)
            descargados.add(info["post_id"])
            resumen["exitosos"] += 1
            resumen["bytes"] += info.get("bytes", 0) or 0
            logger.info(f"✓ Descargado: {release['band']} — {release['album']}")
        else:
            resumen["fallidos"] += 1
            _anotar_fallo(release, mensaje, fallidos, archivo_fallidos)
            logger.error(f"Fallido: {mensaje}")
    return resumen


def comprobar_entorno(destino_base):
    """Las herramientas de extracción están y el destino está montado."""
    faltan = [comando for comando in ("unrar", "7z") if shutil.which(comando) is None]
    if faltan:
        logger.error(f"Faltan herramientas para extraer: {', '.join(faltan)} (unrar, p7zip)")
        return False
    if not os.path.isdir(destino_base):
        logger.error(f"Destino no accesible: {destino_base} (¿mount caído?)")
        return False
    return True


def ejecutar(blogs_elegidos=None, solo_catalogo=False, limite=None, *, destino_base=None, temp_dir=None,
             archivo_catalogo=CATALOGO_FILE, archivo_descargados=descarga.DESCARGADOS_FILE,
             archivo_fallidos=descarga.FALLIDOS_FILE, obtener_json=None, pausa=None):
    """Raspa los blogs, escribe el catálogo y (salvo `solo_catalogo`) baja los discos. Devuelve el código de salida."""
    destino_base = destino_base or descarga.DESTINO_BASE
    temp_dir = temp_dir or descarga.TEMP_DIR
    elegidos = list(blogs_elegidos or BLOGS)
    pausa = pausa or pausar

    registros = []
    try:
        for blog in elegidos:
            entradas = descargar_entradas(blog, obtener_json, pausa)
            logger.info(f"📰 {blog}: {len(entradas)} posts")
            registros.extend(parsear_entrada(blog, entrada) for entrada in entradas)
    except ConnectionError as exc:
        logger.error(str(exc))
        return 1

    marcar_duplicados(registros)
    descargados = descarga.cargar_descargados(archivo_descargados)
    fallidos = descarga.cargar_fallidos(archivo_fallidos)
    marcar_ya_descargados(registros, descargados, fallidos)
    aplicar_filtros_del_canal(registros)
    guardar_catalogo(registros, archivo_catalogo, elegidos)
    logger.info(f"✓ Catálogo escrito en {archivo_catalogo}")
    _mostrar_resumen_catalogo(registros)
    if solo_catalogo:
        return 0

    if not comprobar_entorno(destino_base):
        return 2
    os.makedirs(temp_dir, exist_ok=True)
    try:
        resumen = descargar_registros(registros, destino_base, temp_dir, descargados, fallidos,
                                      archivo_descargados, archivo_fallidos, limite, pausa)
    finally:
        descarga._close_session()
        descarga._cleanup_playwright()
    logger.info("=" * 60)
    logger.info(f"📊 ✓ {resumen['exitosos']} descargados | ⏭️ {resumen['omitidos']} omitidos | "
                f"❌ {resumen['fallidos']} fallidos | {resumen['bytes'] / 1024 ** 2:.1f} MB")
    logger.info(f"📁 Archivos en: {destino_base}")
    return 0
