"""Descarga de los blogs hondureños contra fakes: no hay red y nada se escribe fuera de un directorio temporal."""

import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import requests

import descargar_blogs
from modules import blogs
from modules import descargar_y_organizar as descarga

BASE_MEDIAFIRE = "https://www.mediafire.com/file"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _entrada(titulo, etiquetas=(), cuerpo="", id_post="111"):
    """Una entrada del feed JSON de Blogger con la forma que devuelve de verdad."""
    return {
        "id": {"$t": f"tag:blogger.com,1999:blog-99.post-{id_post}"},
        "published": {"$t": "2026-08-03T16:38:16.532-07:00"},
        "title": {"type": "text", "$t": titulo},
        "category": [{"scheme": "http://www.blogger.com/atom/ns#", "term": t} for t in etiquetas],
        "content": {"type": "html", "$t": cuerpo},
        "link": [
            {"rel": "replies", "type": "text/html", "href": "https://x.blogspot.com/p.html#comment-form"},
            {"rel": "alternate", "type": "text/html", "href": f"https://x.blogspot.com/2026/08/p{id_post}.html"},
        ],
    }


def _mf(clave, nombre="Disco.rar"):
    return f"{BASE_MEDIAFIRE}/{clave}/{nombre}/file"


def _enlace(url, texto="Descargar"):
    return f'<a href="{url}">{texto}</a>'


def _cuerpo(*enlaces, texto="Un saludo a todos."):
    return f'<p>{texto}<br /><br /></p><p>{"&nbsp;".join(enlaces)}</p>'


def _registro(titulo, etiquetas=("-Heavy Metal",), cuerpo=None, id_post="111", blog="metalhonduras"):
    cuerpo = _cuerpo(_enlace(_mf("abc111"))) if cuerpo is None else cuerpo
    return blogs.parsear_entrada(blog, _entrada(titulo, etiquetas, cuerpo, id_post))


REGISTRO_FALSO = '''
import unicodedata
from pathlib import Path


def _compacto(texto):
    texto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in texto if c.isalnum())


def clave(nombre):
    if " - " not in nombre:
        return None
    banda, album = (_compacto(parte) for parte in nombre.split(" - ", 1))
    return f"{banda}|{album}" if banda and album else None


class _Registro:
    def __init__(self, claves):
        self.claves = claves

    def buscar(self, nombre):
        return clave(nombre) in self.claves


def leer(ruta):
    ruta = Path(ruta)
    lineas = ruta.read_text(encoding="utf-8").splitlines() if ruta.exists() else []
    return _Registro({clave(linea.split("\\t")[0]) for linea in lineas if linea})
'''


def _poner_editor(tmp, publicados=(), en_cola=(), lista_negra=""):
    """Un click-auto-editor falso con un registro, una carpeta de la cola y una lista negra."""
    editor = tmp / "editor"
    editor.mkdir()
    (editor / "registro_publicados.py").write_text(REGISTRO_FALSO, encoding="utf-8")
    tsv = editor / "data" / "agente" / "ya_publicados.tsv"
    tsv.parent.mkdir(parents=True)
    tsv.write_text("".join(f"{nombre}\tsubir\tabc\n" for nombre in publicados), encoding="utf-8")
    cola = tmp / "cola" / "Album"
    cola.mkdir(parents=True)
    for nombre in en_cola:
        (cola / nombre).mkdir()
    (editor / "config.py").write_text(
        "from pathlib import Path\n"
        f"DIRS_ORIGEN_RENDER = (Path({str(cola)!r}),)\n"
        f"DIR_RENDERIZANDO = Path({str(tmp / 'renderizando')!r})\n"
        f"DIR_UPLOAD = Path({str(tmp / 'upload')!r})\n"
        f"DIR_CENSURA = Path({str(tmp / 'censura')!r})\n",
        encoding="utf-8")
    (editor / "lista_negra_bandas.txt").write_text(lista_negra, encoding="utf-8")
    return editor


class _ProcesarFalso:
    """Reemplaza a procesar_release: crea la carpeta del release con un tema por link, sin red."""

    def __init__(self, falla=(), mensaje_de_fallo="Todos los links fallaron (definitivo)"):
        self.llamadas = []
        self.falla = set(falla)
        self.mensaje_de_fallo = mensaje_de_fallo

    def __call__(self, release, destino_base, temp_dir, verbose=True, descargados=None,
                 fallidos=None, show_progress=True):
        self.llamadas.append(release)
        url = release["download_links"][0]["url"]
        if url in self.falla:
            return False, self.mensaje_de_fallo, None
        carpeta = Path(destino_base) / descarga.generar_nombre_carpeta(release)
        carpeta.mkdir(parents=True)
        (carpeta / f"{url.split('/')[4]}.mp3").write_bytes(b"audio")
        info = {"post_id": release["post_id"], "band": release["band"], "album": release["album"], "bytes": 5}
        return True, "OK", info


class _Entorno(unittest.TestCase):
    """Un directorio temporal con las rutas que usa la descarga."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # los logs del módulo van a stdout y ensucian la salida de las pruebas
        silencio = mock.patch.object(blogs.logger, "disabled", True)
        silencio.start()
        self.addCleanup(silencio.stop)
        self.tmp = Path(tmp.name)
        self.destino = self.tmp / "destino"
        self.temp = self.tmp / "temp"
        self.destino.mkdir()
        self.temp.mkdir()
        self.archivo_descargados = str(self.tmp / "descargados.txt")
        self.archivo_fallidos = str(self.tmp / "fallidos.txt")

    def descargar(self, registros, procesar, limite=None, pausa=None, descargados=None, leer_anio=None,
                  bajar_imagen=None, tiene_embebida=None):
        descargados = set() if descargados is None else descargados
        pausas = []
        with mock.patch.object(descarga, "procesar_release", procesar), \
                contextlib.redirect_stdout(io.StringIO()):
            resumen = blogs.descargar_registros(
                registros, destino_base=str(self.destino), temp_dir=str(self.temp),
                descargados=descargados, fallidos=set(),
                archivo_descargados=self.archivo_descargados, archivo_fallidos=self.archivo_fallidos,
                limite=limite, pausa=pausa or (lambda: pausas.append(1)),
                leer_anio=leer_anio or (lambda carpeta: ""),
                bajar_imagen=bajar_imagen or (lambda url: None),
                tiene_embebida=tiene_embebida or (lambda carpeta: False))
        self.pausas = len(pausas)
        return resumen

    def carpetas(self):
        return sorted(p.name for p in self.destino.iterdir())


# ---------------------------------------------------------------------------
# Feed
# ---------------------------------------------------------------------------

class PaginacionDelFeedTest(unittest.TestCase):
    def test_sigue_pidiendo_paginas_hasta_la_que_viene_sin_entradas(self):
        # Blogger devuelve menos de lo pedido (tope del servidor): se sigue desde donde quedó
        todas = [_entrada(f"Banda - Disco {n}", id_post=str(n)) for n in range(5)]
        pedidos = []

        def servidor(url):
            pedidos.append(url)
            inicio = int(url.rsplit("start-index=", 1)[1])
            pagina = todas[inicio - 1:inicio - 1 + 2]
            return {"feed": {"entry": pagina}} if pagina else {"feed": {"openSearch$totalResults": {"$t": "5"}}}

        entradas = blogs.descargar_entradas("metalhonduras", obtener_json=servidor, pausa=lambda: None)

        self.assertEqual(entradas, todas)
        self.assertEqual([url.rsplit("start-index=", 1)[1] for url in pedidos], ["1", "3", "5", "6"])
        self.assertTrue(all(url.startswith("https://metalhonduras.blogspot.com/feeds/posts/default?alt=json")
                            and "max-results=150" in url for url in pedidos))

    def test_un_feed_sin_entradas_da_una_lista_vacia_en_una_sola_peticion(self):
        pedidos = []

        def servidor(url):
            pedidos.append(url)
            return {"feed": {}}

        self.assertEqual(blogs.descargar_entradas("honduraspaisdelrock", obtener_json=servidor,
                                                  pausa=lambda: None), [])
        self.assertEqual(len(pedidos), 1)


# ---------------------------------------------------------------------------
# Títulos
# ---------------------------------------------------------------------------

class TituloTest(unittest.TestCase):
    def test_titulos_reales_se_parten_en_banda_album_anio_y_tipo(self):
        casos = [
            ("Astaroth - Letanías de Astaroth", ("Astaroth", "Letanías de Astaroth", "", "Album")),
            ("Corona de Cuervos - Un Punto Muerto EP", ("Corona de Cuervos", "Un Punto Muerto", "", "EP")),
            ("Khaos - Forjados en Rocka [1985]", ("Khaos", "Forjados en Rocka", "1985", "Album")),
            ("Metalurgya - Nickel Metal (2014)", ("Metalurgya", "Nickel Metal", "2014", "Album")),
            ("Diablos Negros - Diablos Negros 1993", ("Diablos Negros", "Diablos Negros", "1993", "Album")),
            ("Profecia - El  Vuelos de los Dragones (demos)",
             ("Profecia", "El Vuelos de los Dragones", "", "Demo")),
            ("Hollow Kingdom - Declive EP", ("Hollow Kingdom", "Declive", "", "EP")),
            ("Enetheris - Singles", ("Enetheris", "Singles", "", "Single")),
        ]
        for titulo, esperado in casos:
            with self.subTest(titulo=titulo):
                t = blogs.parsear_titulo(titulo)
                self.assertEqual((t.banda, t.album, t.anio, t.tipo), esperado)

    def test_el_anio_y_el_tipo_se_combinan_y_un_rango_no_es_un_anio(self):
        casos = [
            ("Sicarius - Ritual de Sadismo EP 2011", ("Ritual de Sadismo", "2011", "EP")),
            ("Abaddon - Abaddon - 2014", ("Abaddon", "2014", "Album")),
            ("Lepra - Abstracto ( Demo 2014 )", ("Abstracto", "2014", "Demo")),
            ("Siddhartha - Ciego de Las Manos (Singles)", ("Ciego de Las Manos", "", "Single")),
            ("Engendro / Tanatos Mundi - The Serpent's Son ( Split )", ("The Serpent's Son", "", "Split")),
            # 2011 al 2013 es un rango de canciones, no el año del disco
            ("Wicked - Canciones 2011 al 2013", ("Canciones 2011 al 2013", "", "Album")),
            # un número que no es un año de 1960 a hoy se queda en el nombre
            ("Maintower - Travesias hacia la torre principal 2", ("Travesias hacia la torre principal 2", "", "Album")),
            ("Banda - Disco 1850", ("Disco 1850", "", "Album")),
            # el marcador al principio da el tipo pero el nombre se queda ("Demo I" no puede quedar en "I")
            ("Agares - Demo I", ("Demo I", "", "Demo")),
            ("Ixkal - EP Desde las Cenizas 2014", ("EP Desde las Cenizas", "2014", "EP")),
            # el año antes del nombre del disco
            ("Orins - 2007 - Prisionero", ("Prisionero", "2007", "Album")),
        ]
        for titulo, (album, anio, tipo) in casos:
            with self.subTest(titulo=titulo):
                t = blogs.parsear_titulo(titulo)
                self.assertEqual((t.album, t.anio, t.tipo), (album, anio, tipo))

    def test_el_pais_entre_parentesis_no_es_parte_de_la_banda(self):
        # con "(Hnd)" pegado, "Blasfemia" en la lista negra no la reconocería
        self.assertEqual(blogs.parsear_titulo("Blasfemia (Hnd) - Pontificado e Imperio").banda, "Blasfemia")

    def test_un_guion_con_espacio_de_un_solo_lado_tambien_separa_banda_y_album(self):
        t = blogs.parsear_titulo("Desmembramiento- Muertos Caminantes EP")
        self.assertEqual((t.banda, t.album, t.tipo), ("Desmembramiento", "Muertos Caminantes", "EP"))
        t = blogs.parsear_titulo("Krisis -Under The Roots of Death (2012)")
        self.assertEqual((t.banda, t.album, t.anio), ("Krisis", "Under The Roots of Death", "2012"))

    def test_un_titulo_sin_separador_no_es_banda_y_album(self):
        # un guion sin espacios es parte del nombre ("Anti-Cristo"), no un separador
        for titulo in ("Discos 2022", "Betrayer", "Horkus Noctum -", "", "Kuarzo-Suelta el veneno EP"):
            with self.subTest(titulo=titulo):
                self.assertIsNone(blogs.parsear_titulo(titulo))


class CompilacionesTest(unittest.TestCase):
    def test_las_compilaciones_se_omiten_y_quedan_en_el_catalogo_con_su_motivo(self):
        for titulo in ("Discos 2022", "Metal 2021 (Singles)", "Metal 2020",
                       "Recopilacion de Metal Honduras - Black & Gothic",
                       "Metal 2020 - 3er. Parte", "Honduras País del Rock - Copilado Vol 3",
                       "Tunkul Metal en Honduras (Recopilatorio)"):
            with self.subTest(titulo=titulo):
                registro = _registro(titulo)
                self.assertEqual(registro["decision"], blogs.OMITIDO)
                self.assertEqual(registro["motivo"], blogs.MOTIVO_COMPILACION)

    def test_un_disco_normal_no_se_toma_por_compilacion(self):
        # "Metal" dentro del nombre de la banda o del disco no hace una compilación
        for titulo in ("Metalurgya - Nickel Metal (2014)", "Astaroth - Letanías de Astaroth",
                       "Delirium - Los Signos Del Fuano"):
            with self.subTest(titulo=titulo):
                self.assertEqual(_registro(titulo)["decision"], blogs.DESCARGAR)

    def test_una_etiqueta_de_compilado_omite_un_post_de_titulo_normal(self):
        registro = _registro("Honduras País del Rock - Lado B Vol. 1", etiquetas=("Copilados", "Madame Gruv"))

        self.assertEqual(registro["decision"], blogs.OMITIDO)


# ---------------------------------------------------------------------------
# Géneros, año del texto y links
# ---------------------------------------------------------------------------

class GenerosTest(unittest.TestCase):
    def test_un_post_con_todos_los_generos_no_rock_se_omite(self):
        registro = _registro("Pez Luna - Apaga la luz", etiquetas=("*Jazz", "*Trova", "Pez Luna"))

        self.assertEqual(registro["decision"], blogs.OMITIDO)
        self.assertEqual(registro["motivo"], blogs.MOTIVO_SIN_ROCK)

    def test_un_post_de_boleros_se_omite(self):
        registro = _registro("Donaldo Umansor - Concierto", etiquetas=("*Boleros", "Donaldo Umansor"))

        self.assertEqual(registro["motivo"], blogs.MOTIVO_SIN_ROCK)

    def test_un_post_con_un_genero_rock_entre_los_no_rock_se_baja(self):
        registro = _registro("Simon - Dutiful Daugthter", etiquetas=("*Folk", "*Jazz", "*Rock", "Simon"))

        self.assertEqual(registro["decision"], blogs.DESCARGAR)

    def test_un_post_con_solo_nombres_de_banda_se_baja(self):
        registro = _registro("Alud - Alud", etiquetas=("Alud", "Wilmer Alvarez", "demos."))

        self.assertEqual(registro["decision"], blogs.DESCARGAR)

    def test_las_etiquetas_se_comparan_sin_mayusculas_ni_tildes(self):
        # Each rock tag goes with a non-rock one: if it is not recognised, the post is omitted.
        for etiquetas in (("*PSICODÉLICO", "*jazz"), ("-Death Metal", "*folk"), ("Rock Surf", "*latin")):
            with self.subTest(etiquetas=etiquetas):
                self.assertEqual(_registro("Banda - Disco", etiquetas=etiquetas)["decision"], blogs.DESCARGAR)

    def test_un_post_sin_etiquetas_se_baja(self):
        self.assertEqual(_registro("Banda - Disco", etiquetas=())["decision"], blogs.DESCARGAR)


class AnioDelTextoTest(unittest.TestCase):
    def _anio(self, texto, titulo="Banda - Disco"):
        return _registro(titulo, cuerpo=_cuerpo(_enlace(_mf("k1")), texto=texto))["year"]

    def test_toma_el_anio_de_lanzado_en(self):
        self.assertEqual(self._anio("Es el segundo disco de la banda lanzado en el 2006. Tiene 11 temas."), "2006")
        self.assertEqual(self._anio("El disco fue lanzado en 2011."), "2011")

    def test_no_toma_el_primer_anio_que_aparece_en_la_biografia(self):
        self.assertEqual(self._anio("La banda fue formada en el año de 1996 en San Pedro Sula."), "")
        self.assertEqual(
            self._anio("Formada en el año de 1996, grabaron en 1999 y fue lanzado en el 2001."), "2001")

    def test_el_anio_del_titulo_gana_al_del_texto(self):
        self.assertEqual(self._anio("Lanzado en el 2006.", titulo="Banda - Disco (2014)"), "2014")


IMAGEN_POST = ("https://blogger.googleusercontent.com/img/b/R29vZ2xl/AVvXsEjyFYPx/s320/"
               "24888_102428493133676_n.jpg")


class ImagenDelPostTest(unittest.TestCase):
    def test_el_catalogo_guarda_la_primera_imagen_del_post_en_tamano_grande(self):
        cuerpo = _cuerpo(_enlace(_mf("abc1")),
                         texto=f'<img src="{IMAGEN_POST}" /><img src="https://x.bp.blogspot.com/otra.jpg" />')

        registro = _registro("Profecia - Guerras Legendarias", cuerpo=cuerpo)

        self.assertEqual(registro["imagen"], IMAGEN_POST.replace("/s320/", "/s1600/"))

    def test_un_post_sin_imagen_no_tiene_imagen(self):
        self.assertEqual(_registro("Profecia - Guerras Legendarias")["imagen"], "")


class LinksTest(unittest.TestCase):
    def test_solo_cuentan_los_links_de_mediafire_sin_importar_el_orden_de_los_atributos(self):
        cuerpo = ('<a class="x" target="_blank" href="http://www.mediafire.com/?abc123def456">Bajar</a> '
                  '<a href="https://www.dropbox.com/s/xyz/disco.zip?dl=0">Dropbox</a> '
                  '<a href="http://www.facebook.com/banda">Facebook</a>')

        registro = _registro("Banda - Disco", cuerpo=cuerpo)

        self.assertEqual([l["url"] for l in registro["download_links"]], ["http://www.mediafire.com/?abc123def456"])

    def test_un_post_sin_link_de_mediafire_se_omite(self):
        registro = _registro("Banda - Disco", cuerpo=_cuerpo(_enlace("https://www.dropbox.com/s/x/d.zip")))

        self.assertEqual(registro["decision"], blogs.OMITIDO)
        self.assertEqual(registro["motivo"], blogs.MOTIVO_SIN_MEDIAFIRE)

    def test_el_mismo_archivo_repetido_o_con_otro_formato_de_url_es_un_solo_link(self):
        cuerpo = _cuerpo(_enlace("http://www.mediafire.com/download/iy434l4634nbgy8/La_Funky.zip", "Uno"),
                         _enlace("https://www.mediafire.com/file/iy434l4634nbgy8/La_Funky.zip/file", "Dos"),
                         _enlace("http://www.mediafire.com/download/iy434l4634nbgy8/La_Funky.zip", "Tres"))

        registro = _registro("Madame Gruv - La Funky", cuerpo=cuerpo)

        self.assertEqual(len(registro["download_links"]), 1)
        self.assertFalse(registro["links_son_partes"])
        self.assertEqual(registro["decision"], blogs.DESCARGAR)

    def test_la_contrasena_del_texto_pasa_al_link(self):
        registro = _registro("Banda - Disco", cuerpo=_cuerpo(
            _enlace(_mf("k1")), texto="Mp3 320 Kbps PassWord Contraseña Senha: NecroThrash"))

        self.assertEqual(registro["download_links"][0]["password"], "NecroThrash")

    def test_sin_contrasena_en_el_texto_el_link_queda_sin_ella(self):
        registro = _registro("Banda - Disco", cuerpo=_cuerpo(
            _enlace(_mf("k1")), texto="Password WickedChan sido pioneras en los generos."))

        self.assertEqual(registro["download_links"][0]["password"], "")

    def test_el_texto_plano_del_catalogo_no_trae_html_ni_nbsp(self):
        registro = _registro("Banda - Disco", cuerpo=_cuerpo(_enlace(_mf("k1")), _enlace(_mf("k2")),
                                                       texto="Hola &amp; adiós"))

        self.assertIn("Hola & adiós", registro["texto"])
        self.assertIn("Descargar Descargar", registro["texto"])
        self.assertNotIn("<", registro["texto"])
        self.assertNotIn("\xa0", registro["texto"])

    def test_el_post_id_lleva_el_blog_y_el_id_estable_de_la_entrada(self):
        registro = _registro("Banda - Disco", id_post="8945", blog="honduraspaisdelrock")

        self.assertEqual(registro["post_id"], "blogger:honduraspaisdelrock:tag:blogger.com,1999:blog-99.post-8945")


class PartesTest(unittest.TestCase):
    def test_los_links_que_son_partes_de_un_mismo_release_se_marcan_como_partes(self):
        casos = {
            "texto": _cuerpo(_enlace(_mf("a1", "Disco.zip"), "Parte 1"), _enlace(_mf("a2", "Disco2.zip"), "Parte 2")),
            "nombre de archivo": _cuerpo(_enlace(_mf("b1", "X%2C+parte+1.zip"), "Link 1"),
                                         _enlace(_mf("b2", "X%2C+parte+2.zip"), "Link 2")),
            "primera y segunda": _cuerpo(_enlace(_mf("c1"), "Primera parte"), _enlace(_mf("c2"), "Segunda parte")),
        }
        for nombre, cuerpo in casos.items():
            with self.subTest(caso=nombre):
                registro = _registro("Xendra - Xendra", cuerpo=cuerpo)
                self.assertEqual(registro["decision"], blogs.DESCARGAR)
                self.assertTrue(registro["links_son_partes"])
                self.assertEqual(len(registro["download_links"]), 2)

    def test_varios_links_que_no_son_partes_no_se_mezclan_en_un_release(self):
        # dos discos distintos de un mismo post: bajar uno solo los nombraría mal, juntarlos los mezclaría
        cuerpo = _cuerpo(_enlace(_mf("d1", "Guerrero.rar"), "Guerrero"), _enlace(_mf("d2", "Demo.rar"), "Demo 2000"))

        registro = _registro("Alas de Metal - Guerrero (singles)", cuerpo=cuerpo)

        self.assertEqual(registro["decision"], blogs.OMITIDO)
        self.assertEqual(registro["motivo"], blogs.MOTIVO_LINKS_AMBIGUOS)

    def test_un_link_con_parte_y_otro_sin_ella_tampoco_son_partes(self):
        cuerpo = _cuerpo(_enlace(_mf("e1", "A.rar"), "Parte 1"), _enlace(_mf("e2", "B.rar"), "Bonus"))

        self.assertEqual(_registro("Banda - Disco", cuerpo=cuerpo)["motivo"], blogs.MOTIVO_LINKS_AMBIGUOS)


# ---------------------------------------------------------------------------
# Duplicados y lo que ya tiene el canal
# ---------------------------------------------------------------------------

class DuplicadosTest(_Entorno):
    def test_el_mismo_album_en_los_dos_blogs_se_baja_una_sola_vez(self):
        uno = _registro("Los Larva - Máquina del Tiempo y Espacio", id_post="1")
        otro = _registro("Los Larva - Maquina del Tiempo y Espacio", id_post="2", blog="honduraspaisdelrock")
        distinto = _registro("Los Larva - El Valle de las Serpientes", id_post="3")

        blogs.marcar_duplicados([uno, otro, distinto])

        self.assertEqual([r["decision"] for r in (uno, otro, distinto)],
                         [blogs.DESCARGAR, blogs.OMITIDO, blogs.DESCARGAR])
        self.assertEqual(otro["motivo"], blogs.MOTIVO_DUPLICADO)

    def test_un_post_ya_descargado_no_se_vuelve_a_bajar(self):
        # el helper real lee el archivo: "post_id|banda|album"
        registro = _registro("Banda - Disco", id_post="7")
        Path(self.archivo_descargados).write_text(
            f"# Releases descargados\n{registro['post_id']}|Banda|Disco\n", encoding="utf-8")
        descargados = descarga.cargar_descargados(self.archivo_descargados)
        procesar = _ProcesarFalso()

        resumen = self.descargar([registro], procesar, descargados=descargados)

        self.assertEqual(procesar.llamadas, [])
        self.assertEqual((resumen["exitosos"], resumen["omitidos"]), (0, 1))

    def test_el_catalogo_marca_lo_que_ya_esta_en_descargados(self):
        registro = _registro("Banda - Disco", id_post="7")
        Path(self.archivo_descargados).write_text(f"{registro['post_id']}|Banda|Disco\n", encoding="utf-8")

        blogs.marcar_ya_descargados([registro], descarga.cargar_descargados(self.archivo_descargados), set())

        self.assertEqual((registro["decision"], registro["motivo"]), (blogs.OMITIDO, blogs.MOTIVO_YA_DESCARGADO))

    def test_lo_que_se_baja_queda_anotado_y_la_corrida_siguiente_no_lo_repite(self):
        registro = _registro("Banda - Disco", id_post="8")
        procesar = _ProcesarFalso()

        primera = self.descargar([registro], procesar)
        descargados = descarga.cargar_descargados(self.archivo_descargados)
        segunda = self.descargar([registro], procesar, descargados=descargados)

        self.assertEqual((primera["exitosos"], segunda["exitosos"], segunda["omitidos"]), (1, 0, 1))
        self.assertEqual(len(procesar.llamadas), 1)

    def test_un_post_con_link_fallido_antes_se_omite(self):
        registro = _registro("Banda - Disco", id_post="9")

        blogs.marcar_ya_descargados([registro], set(), {registro["post_id"]})

        self.assertEqual(registro["motivo"], blogs.MOTIVO_FALLIDO_ANTES)


class FiltrosDelCanalTest(_Entorno):
    def test_no_baja_lo_publicado_lo_que_esta_en_la_cola_ni_las_bandas_de_la_lista_negra(self):
        editor = _poner_editor(
            self.tmp, publicados=["Pigto - The Collector"],
            en_cola=["Otra Banda - Disco"], lista_negra="# Aceptada\nProphecy\n")
        registros = [
            _registro("PIGTO - The Collector", id_post="1"),
            _registro("Otra Banda - Disco", id_post="2"),
            _registro("Próphecy - Cold Winds", id_post="3"),
            _registro("Prophecy of Doom - Cold Winds", id_post="4"),
            _registro("Aceptada - Disco", id_post="5"),
        ]

        with mock.patch.dict(os.environ, {"CLICK_AUTO_EDITOR_DIR": str(editor)}), \
                contextlib.redirect_stdout(io.StringIO()):
            blogs.aplicar_filtros_del_canal(registros)

        self.assertEqual([r["motivo"] for r in registros],
                         [blogs.MOTIVO_PUBLICADO, blogs.MOTIVO_EN_COLA, blogs.MOTIVO_BANDA_BLOQUEADA, "", ""])
        self.assertEqual([r["decision"] for r in registros],
                         [blogs.OMITIDO, blogs.OMITIDO, blogs.OMITIDO, blogs.DESCARGAR, blogs.DESCARGAR])

    def test_sin_el_codigo_de_click_auto_editor_avisa_y_no_omite_nada(self):
        registros = [_registro("Banda - Disco")]
        salida = io.StringIO()

        with mock.patch.dict(os.environ, {"CLICK_AUTO_EDITOR_DIR": str(self.tmp / "sin-editor")}), \
                contextlib.redirect_stdout(salida):
            blogs.aplicar_filtros_del_canal(registros)

        self.assertEqual(registros[0]["decision"], blogs.DESCARGAR)
        self.assertIn("No encontré", salida.getvalue())

    def test_lo_ya_omitido_no_se_vuelve_a_preguntar_al_canal(self):
        # un omitido por compilación no debe cambiar de motivo aunque la banda esté en la lista negra
        editor = _poner_editor(self.tmp, lista_negra="Metal 2021\n")
        registro = _registro("Metal 2021 - Singles")

        with mock.patch.dict(os.environ, {"CLICK_AUTO_EDITOR_DIR": str(editor)}), \
                contextlib.redirect_stdout(io.StringIO()):
            blogs.aplicar_filtros_del_canal([registro])

        self.assertNotEqual(registro["motivo"], blogs.MOTIVO_BANDA_BLOQUEADA)


# ---------------------------------------------------------------------------
# Descarga
# ---------------------------------------------------------------------------

class DescargaTest(_Entorno):
    def test_un_release_con_un_link_se_baja_directo_al_destino_con_procesar_release(self):
        registro = _registro("Khaos - Forjados en Rocka [1985]", id_post="1")
        procesar = _ProcesarFalso()

        resumen = self.descargar([registro], procesar)

        self.assertEqual(self.carpetas(), ["Khaos - Forjados en Rocka (1985)"])
        self.assertEqual(len(procesar.llamadas), 1)
        self.assertEqual(resumen["exitosos"], 1)
        self.assertIn(registro["post_id"], Path(self.archivo_descargados).read_text(encoding="utf-8"))

    def test_las_partes_de_un_release_caen_todas_en_la_misma_carpeta(self):
        cuerpo = _cuerpo(_enlace(_mf("p1", "X%2C+parte+1.zip"), "Link 1"),
                         _enlace(_mf("p2", "X%2C+parte+2.zip"), "Link 2"))
        registro = _registro("Xendra - Xendra", cuerpo=cuerpo, id_post="2")
        procesar = _ProcesarFalso()

        resumen = self.descargar([registro], procesar)

        self.assertEqual(self.carpetas(), ["Xendra - Xendra"])
        self.assertEqual(sorted(p.name for p in (self.destino / "Xendra - Xendra").iterdir()),
                         ["p1.mp3", "p2.mp3"])
        # cada llamada baja una parte: procesar_release las trata como alternativas
        self.assertEqual([[l["url"] for l in r["download_links"]] for r in procesar.llamadas],
                         [[_mf("p1", "X%2C+parte+1.zip")], [_mf("p2", "X%2C+parte+2.zip")]])
        self.assertEqual(resumen["exitosos"], 1)
        self.assertEqual(os.listdir(self.temp), [])
        self.assertEqual(self.pausas, 1, "tiene que haber una pausa entre una parte y la siguiente")

    def test_dos_partes_con_un_archivo_del_mismo_nombre_no_se_pisan(self):
        # las dos partes traen "cover.jpg": una sobrescribiría a la otra y perdería datos
        class ConPortada(_ProcesarFalso):
            def __call__(self, release, destino_base, *args, **kwargs):
                resultado = super().__call__(release, destino_base, *args, **kwargs)
                carpeta = Path(destino_base) / descarga.generar_nombre_carpeta(release)
                (carpeta / "cover.jpg").write_bytes(release["download_links"][0]["url"].encode())
                return resultado

        cuerpo = _cuerpo(_enlace(_mf("p1"), "Parte 1"), _enlace(_mf("p2"), "Parte 2"))
        registro = _registro("Xendra - Xendra", cuerpo=cuerpo, id_post="2")

        self.descargar([registro], ConPortada())

        archivos = sorted(p.name for p in (self.destino / "Xendra - Xendra").iterdir())
        self.assertEqual(len(archivos), 4)
        self.assertEqual(sum(1 for a in archivos if a.startswith("cover")), 2)

    def test_si_una_parte_falla_no_queda_nada_a_medias_en_el_destino(self):
        # una carpeta con la mitad del disco en la cola se renderizaría incompleta
        cuerpo = _cuerpo(_enlace(_mf("p1"), "Parte 1"), _enlace(_mf("p2"), "Parte 2"))
        registro = _registro("Xendra - Xendra", cuerpo=cuerpo, id_post="2")
        procesar = _ProcesarFalso(falla={_mf("p2")})

        resumen = self.descargar([registro], procesar)

        self.assertEqual(self.carpetas(), [])
        self.assertEqual(os.listdir(self.temp), [])
        self.assertEqual((resumen["exitosos"], resumen["fallidos"]), (0, 1))
        self.assertNotIn(registro["post_id"], Path(self.archivo_descargados).read_text(encoding="utf-8")
                         if Path(self.archivo_descargados).exists() else "")

    def test_si_el_destino_ya_tiene_el_release_no_baja_ninguna_parte(self):
        cuerpo = _cuerpo(_enlace(_mf("p1"), "Parte 1"), _enlace(_mf("p2"), "Parte 2"))
        registro = _registro("Xendra - Xendra", cuerpo=cuerpo, id_post="2")
        (self.destino / "Xendra - Xendra").mkdir()
        procesar = _ProcesarFalso()

        resumen = self.descargar([registro], procesar)

        self.assertEqual(procesar.llamadas, [])
        self.assertEqual(resumen["omitidos"], 1)

    def test_un_link_que_falla_para_siempre_queda_como_definitivo_y_uno_parcial_no_se_anota(self):
        definitivo = _registro("Banda - Muerto", id_post="3", cuerpo=_cuerpo(_enlace(_mf("m1"))))
        parcial = _registro("Banda - Cortado", id_post="4", cuerpo=_cuerpo(_enlace(_mf("m2"))))
        self.descargar([definitivo], _ProcesarFalso(falla={_mf("m1")}))
        self.descargar([parcial], _ProcesarFalso(falla={_mf("m2")}, mensaje_de_fallo="Descarga parcial"))

        lineas = Path(self.archivo_fallidos).read_text(encoding="utf-8").splitlines()
        anotadas = [l for l in lineas if l and not l.startswith("#")]

        self.assertEqual(len(anotadas), 1)
        self.assertTrue(anotadas[0].startswith(definitivo["post_id"] + "|"))
        self.assertIn("[PERM]", anotadas[0])

    def test_el_limite_corta_despues_de_N_releases_y_solo_baja_los_marcados_para_bajar(self):
        registros = [_registro(f"Banda - Disco {n}", id_post=str(n), cuerpo=_cuerpo(_enlace(_mf(f"k{n}"))))
                     for n in range(4)]
        registros[0]["decision"] = blogs.OMITIDO
        procesar = _ProcesarFalso()

        resumen = self.descargar(registros, procesar, limite=2)

        self.assertEqual([r["album"] for r in procesar.llamadas], ["Disco 1", "Disco 2"])
        self.assertEqual(resumen["exitosos"], 2)

    def test_hay_una_pausa_entre_un_release_y_el_siguiente_pero_no_antes_del_primero(self):
        registros = [_registro(f"Banda - Disco {n}", id_post=str(n), cuerpo=_cuerpo(_enlace(_mf(f"k{n}"))))
                     for n in range(3)]

        self.descargar(registros, _ProcesarFalso())

        self.assertEqual(self.pausas, 2)

    def test_un_release_sin_anio_toma_el_de_los_tags_en_el_nombre_de_la_carpeta(self):
        # sin año, buscar de click-auto-editor lo deja al final de una cola de miles de álbumes
        registro = _registro("Astaroth - Letanías de Astaroth", id_post="1")
        leidos = []

        self.descargar([registro], _ProcesarFalso(), leer_anio=lambda c: leidos.append(c.name) or "2001")

        self.assertEqual(self.carpetas(), ["Astaroth - Letanías de Astaroth (2001)"])
        self.assertEqual(leidos, ["Astaroth - Letanías de Astaroth"])

    def test_un_release_con_anio_en_el_titulo_no_se_cambia_por_el_de_los_tags(self):
        registro = _registro("Khaos - Forjados en Rocka [1985]", id_post="1")

        self.descargar([registro], _ProcesarFalso(), leer_anio=lambda c: "2010")

        self.assertEqual(self.carpetas(), ["Khaos - Forjados en Rocka (1985)"])

    def test_el_anio_de_los_tags_no_pisa_una_carpeta_que_ya_tiene_ese_nombre(self):
        (self.destino / "Astaroth - Letanías de Astaroth (2001)").mkdir()
        registro = _registro("Astaroth - Letanías de Astaroth", id_post="1")

        self.descargar([registro], _ProcesarFalso(), leer_anio=lambda c: "2001")

        self.assertEqual(self.carpetas(),
                         ["Astaroth - Letanías de Astaroth", "Astaroth - Letanías de Astaroth (2001)"])

    def test_las_partes_sin_anio_tambien_toman_el_de_los_tags(self):
        cuerpo = _cuerpo(_enlace(_mf("p1", "X%2C+parte+1.zip"), "Link 1"),
                         _enlace(_mf("p2", "X%2C+parte+2.zip"), "Link 2"))
        registro = _registro("Xendra - Xendra", cuerpo=cuerpo, id_post="1")

        self.descargar([registro], _ProcesarFalso(), leer_anio=lambda c: "2017")

        self.assertEqual(self.carpetas(), ["Xendra - Xendra (2017)"])

    def test_un_disco_sin_portada_toma_la_imagen_del_post_como_cover(self):
        # sin portada el servicio no puede mostrar el álbum ni el render tiene qué poner
        cuerpo = _cuerpo(_enlace(_mf("abc1")), texto=f'<img src="{IMAGEN_POST}" />')
        registro = _registro("Profecia - Guerras Legendarias", cuerpo=cuerpo, id_post="1")
        pedidas = []

        resumen = self.descargar([registro], _ProcesarFalso(),
                                 bajar_imagen=lambda url: pedidas.append(url) or (b"\xff\xd8jpeg", ".jpg"))

        carpeta = self.destino / "Profecia - Guerras Legendarias"
        self.assertEqual((carpeta / "cover.jpg").read_bytes(), b"\xff\xd8jpeg")
        self.assertEqual(pedidas, [IMAGEN_POST.replace("/s320/", "/s1600/")])
        self.assertEqual(resumen["exitosos"], 1)

    def test_un_disco_que_ya_trae_imagen_no_baja_la_del_post(self):
        cuerpo = _cuerpo(_enlace(_mf("abc1")), texto=f'<img src="{IMAGEN_POST}" />')
        registro = _registro("Profecia - Guerras Legendarias", cuerpo=cuerpo, id_post="1")

        class ConImagen(_ProcesarFalso):
            def __call__(self, release, destino_base, *args, **kwargs):
                resultado = super().__call__(release, destino_base, *args, **kwargs)
                (Path(destino_base) / descarga.generar_nombre_carpeta(release) / "Front.JPG").write_bytes(b"img")
                return resultado

        pedidas = []
        self.descargar([registro], ConImagen(), bajar_imagen=lambda url: pedidas.append(url))

        self.assertEqual(pedidas, [])
        self.assertFalse((self.destino / "Profecia - Guerras Legendarias" / "cover.jpg").exists())

    def test_un_disco_con_portada_embebida_en_el_audio_no_baja_la_del_post(self):
        cuerpo = _cuerpo(_enlace(_mf("abc1")), texto=f'<img src="{IMAGEN_POST}" />')
        registro = _registro("Astaroth - Letanías de Astaroth", cuerpo=cuerpo, id_post="1")
        pedidas = []

        self.descargar([registro], _ProcesarFalso(), bajar_imagen=lambda url: pedidas.append(url),
                       tiene_embebida=lambda carpeta: True)

        self.assertEqual(pedidas, [])

    def test_si_la_imagen_no_se_puede_bajar_el_disco_queda_igual_descargado(self):
        cuerpo = _cuerpo(_enlace(_mf("abc1")), texto=f'<img src="{IMAGEN_POST}" />')
        registro = _registro("Profecia - Guerras Legendarias", cuerpo=cuerpo, id_post="1")

        resumen = self.descargar([registro], _ProcesarFalso(), bajar_imagen=lambda url: None)

        self.assertEqual(resumen["exitosos"], 1)
        self.assertEqual(sorted(p.name for p in (self.destino / "Profecia - Guerras Legendarias").iterdir()),
                         ["abc1.mp3"])

    def test_la_portada_va_a_la_carpeta_con_el_anio_de_los_tags(self):
        cuerpo = _cuerpo(_enlace(_mf("abc1")), texto=f'<img src="{IMAGEN_POST}" />')
        registro = _registro("Profecia - Guerras Legendarias", cuerpo=cuerpo, id_post="1")

        self.descargar([registro], _ProcesarFalso(), leer_anio=lambda c: "2010",
                       bajar_imagen=lambda url: (b"png", ".png"))

        self.assertTrue((self.destino / "Profecia - Guerras Legendarias (2010)" / "cover.png").is_file())

    def test_la_pausa_por_defecto_es_de_al_menos_un_segundo(self):
        with mock.patch("time.sleep") as dormir:
            for _ in range(200):
                blogs.pausar()

        self.assertGreaterEqual(min(c.args[0] for c in dormir.call_args_list), 1.0)

    def test_sin_pausa_inyectada_espera_entre_discos_y_entre_paginas_del_feed(self):
        # Without the pause, every request to Mediafire and Blogger goes out back to back.
        registros = [_registro("Banda A - Disco", id_post="1", cuerpo=_cuerpo(_enlace(_mf("a1")))),
                     _registro("Banda B - Disco", id_post="2", cuerpo=_cuerpo(_enlace(_mf("b1"))))]

        def servidor(url):
            inicio = int(url.rsplit("start-index=", 1)[1])
            return {"feed": {"entry": [_entrada("Banda - Disco", id_post="1")] if inicio == 1 else []}}

        with mock.patch("time.sleep") as dormir, \
                mock.patch.object(descarga, "procesar_release", _ProcesarFalso()), \
                contextlib.redirect_stdout(io.StringIO()):
            blogs.descargar_registros(
                registros, destino_base=str(self.destino), temp_dir=str(self.temp), descargados=set(),
                fallidos=set(), archivo_descargados=self.archivo_descargados,
                archivo_fallidos=self.archivo_fallidos, leer_anio=lambda c: "",
                bajar_imagen=lambda url: None, tiene_embebida=lambda c: False)
            entre_discos = [c.args[0] for c in dormir.call_args_list]
            dormir.reset_mock()
            blogs.descargar_entradas("metalhonduras", obtener_json=servidor)
            entre_paginas = [c.args[0] for c in dormir.call_args_list]

        self.assertEqual((len(entre_discos), len(entre_paginas)), (1, 1))
        self.assertGreaterEqual(min(entre_discos + entre_paginas), 1.0)


# ---------------------------------------------------------------------------
# Catálogo y orquestación
# ---------------------------------------------------------------------------

class CatalogoTest(_Entorno):
    def _correr(self, solo_catalogo, procesar, limite=None, solo_blog=None, extra=(), editor=None):
        entradas = {
            "metalhonduras": [
                _entrada("Astaroth - Letanías de Astaroth", ["-Black Metal"], _cuerpo(_enlace(_mf("a1"))), "1"),
                _entrada("Discos 2022", [], _cuerpo(_enlace(_mf("a2"))), "2"),
                _entrada("MH perfiles - Luis Linares", ["-Gothic Metal"], "<p>Solo texto</p>", "3"),
                *extra,
            ],
            "honduraspaisdelrock": [
                _entrada("Pez Luna - Apaga la luz", ["*Jazz", "*Trova"], _cuerpo(_enlace(_mf("b1"))), "4"),
                _entrada("Los Poetas - Disco", ["*Rock"], _cuerpo(_enlace(_mf("b2"))), "5"),
            ],
        }

        def servidor(url):
            blog = url.split("//")[1].split(".")[0]
            inicio = int(url.rsplit("start-index=", 1)[1])
            pagina = entradas[blog][inicio - 1:]
            return {"feed": {"entry": pagina}} if pagina else {"feed": {}}

        with mock.patch.dict(os.environ, {"CLICK_AUTO_EDITOR_DIR": str(editor or self.tmp / "sin-editor")}), \
                mock.patch.object(descarga, "procesar_release", procesar), \
                mock.patch.object(blogs, "comprobar_entorno", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()):
            return blogs.ejecutar(
                blogs_elegidos=[solo_blog] if solo_blog else None, solo_catalogo=solo_catalogo, limite=limite,
                destino_base=str(self.destino), temp_dir=str(self.temp),
                archivo_catalogo=str(self.tmp / "catalogo.json"),
                archivo_descargados=self.archivo_descargados, archivo_fallidos=self.archivo_fallidos,
                obtener_json=servidor, pausa=lambda: None)

    def _catalogo(self):
        import json
        return json.loads((self.tmp / "catalogo.json").read_text(encoding="utf-8"))

    def test_solo_catalogo_escribe_todos_los_posts_con_su_motivo_y_no_baja_nada(self):
        procesar = _ProcesarFalso()

        self._correr(solo_catalogo=True, procesar=procesar)

        catalogo = self._catalogo()
        self.assertEqual(procesar.llamadas, [])
        self.assertEqual(self.carpetas(), [])
        self.assertEqual(len(catalogo), 5, "tiene que estar cada post, también los omitidos")
        por_titulo = {r["titulo"]: r for r in catalogo}
        self.assertEqual(por_titulo["Astaroth - Letanías de Astaroth"]["decision"], blogs.DESCARGAR)
        self.assertEqual(por_titulo["MH perfiles - Luis Linares"]["motivo"], blogs.MOTIVO_SIN_MEDIAFIRE)
        self.assertEqual(por_titulo["Pez Luna - Apaga la luz"]["motivo"], blogs.MOTIVO_SIN_ROCK)
        self.assertIn("Un saludo a todos.", por_titulo["Astaroth - Letanías de Astaroth"]["texto"])
        self.assertEqual(por_titulo["Astaroth - Letanías de Astaroth"]["download_links"][0]["url"], _mf("a1"))

    def test_con_descarga_baja_los_marcados_y_el_catalogo_queda_escrito_antes(self):
        # A run cut short mid-download must still leave the catalogue; and the run must not
        # download a repeated post, one already downloaded, or a blacklisted band.
        catalogo = self.tmp / "catalogo.json"
        escrito_al_bajar = []
        falso = _ProcesarFalso()

        def procesar(release, *args, **kwargs):
            escrito_al_bajar.append(catalogo.exists())
            return falso(release, *args, **kwargs)

        repetido = _entrada("Astaroth - Letanías de Astaroth", ["-Black Metal"], _cuerpo(_enlace(_mf("a9"))), "9")
        vetada = _entrada("Banda Vetada - Disco", ["-Heavy Metal"], _cuerpo(_enlace(_mf("a8"))), "8")
        poetas = blogs.parsear_entrada("honduraspaisdelrock", _entrada("Los Poetas - Disco", ["*Rock"], "", "5"))
        descarga.guardar_descargado(poetas["post_id"], poetas["band"], poetas["album"], self.archivo_descargados)
        editor = _poner_editor(self.tmp, lista_negra="Banda Vetada\n")

        self._correr(solo_catalogo=False, procesar=procesar, extra=[repetido, vetada], editor=editor)

        self.assertEqual(self.carpetas(), ["Astaroth - Letanías de Astaroth"])
        self.assertEqual(escrito_al_bajar, [True])
        motivos = {r["post_id"].rsplit("-", 1)[1]: r["motivo"] for r in self._catalogo()}
        self.assertEqual(len(motivos), 7)
        self.assertEqual((motivos["1"], motivos["9"], motivos["5"], motivos["8"]),
                         ("", blogs.MOTIVO_DUPLICADO, blogs.MOTIVO_YA_DESCARGADO, blogs.MOTIVO_BANDA_BLOQUEADA))

    def test_el_limite_llega_hasta_la_descarga(self):
        procesar = _ProcesarFalso()

        self._correr(solo_catalogo=False, procesar=procesar, limite=1)

        self.assertEqual(len(procesar.llamadas), 1)

    def test_correr_con_un_solo_blog_no_borra_los_posts_del_otro_del_catalogo(self):
        self._correr(solo_catalogo=True, procesar=_ProcesarFalso())
        self._correr(solo_catalogo=True, procesar=_ProcesarFalso(), solo_blog="metalhonduras")

        blogs_en_catalogo = sorted({r["blog"] for r in self._catalogo()})

        self.assertEqual(blogs_en_catalogo, ["honduraspaisdelrock", "metalhonduras"])
        self.assertEqual(len(self._catalogo()), 5)

    def test_correr_otra_vez_un_blog_reemplaza_sus_posts_en_vez_de_duplicarlos(self):
        self._correr(solo_catalogo=True, procesar=_ProcesarFalso())
        self._correr(solo_catalogo=True, procesar=_ProcesarFalso())

        self.assertEqual(len(self._catalogo()), 5)


class LineaDeComandosTest(unittest.TestCase):
    def _correr(self, *argumentos):
        with mock.patch.object(blogs, "ejecutar", return_value=0) as ejecutar:
            descargar_blogs.main(list(argumentos))
        return ejecutar.call_args.kwargs

    def test_las_opciones_llegan_a_ejecutar(self):
        self.assertEqual(self._correr("--solo-catalogo", "--blog", "metalhonduras", "--limite", "3"),
                         {"blogs_elegidos": ["metalhonduras"], "solo_catalogo": True, "limite": 3})
        self.assertEqual(self._correr(), {"blogs_elegidos": None, "solo_catalogo": False, "limite": None})

    def test_un_limite_menor_a_uno_o_un_blog_desconocido_se_rechazan(self):
        for argumentos in (["--limite", "0"], ["--limite", "x"], ["--blog", "otro"]):
            with self.subTest(argumentos=argumentos), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                descargar_blogs.main(argumentos)


# ---------------------------------------------------------------------------
# Mediafire de hoy
# ---------------------------------------------------------------------------

PAGINA_MEDIAFIRE = (
    '<html><body><div class="download_link"><a class="input popsok" aria-label="Download file" '
    'href="http://download1348.mediafire.com/clave123/engendro.rar" id="downloadButton" '
    'rel="nofollow">Download (3MB)</a></div></body></html>'
)


class _Respuesta:
    def __init__(self, url, text="", contenido=b"", headers=None):
        self.status_code = 200
        self.url = url
        self.text = text
        self.contenido = contenido
        self.headers = headers or {}

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        yield self.contenido


class _Sesion:
    def __init__(self, rutas):
        self.rutas = rutas
        self.pedidos = []

    def get(self, url, **kwargs):
        self.pedidos.append(url)
        if url not in self.rutas:
            raise requests.ConnectionError(f"sin ruta fake para {url}")
        return self.rutas[url]


class MediafireTest(unittest.TestCase):
    def test_la_pagina_de_mediafire_de_hoy_se_resuelve_al_link_directo(self):
        # el href va ANTES del id en el <a id="downloadButton">; si el patrón no lo reconoce, ningún link baja
        pagina = "https://www.mediafire.com/file/5zmnyyri0ou/engendro.rar/file"
        # la página trae el link con http y el módulo lo pide con https
        directo = "https://download1348.mediafire.com/clave123/engendro.rar"
        contenido = io.BytesIO()
        with zipfile.ZipFile(contenido, "w") as zf:
            zf.writestr("Engendro/01 - Tema.mp3", b"\xff\xfb" + b"\x00" * 4000)
        sesion = _Sesion({
            pagina: _Respuesta(pagina, text=PAGINA_MEDIAFIRE, headers={"content-type": "text/html; charset=UTF-8"}),
            directo: _Respuesta(directo, contenido=contenido.getvalue(),
                                headers={"content-type": "application/octet-stream",
                                         "content-disposition": 'attachment; filename="engendro.rar"'}),
        })

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(descarga, "_get_session", return_value=sesion), \
                mock.patch.object(descarga.time, "sleep"):
            archivo, parcial = descarga.descargar_mediafire(pagina, tmp, verbose=False, show_progress=False)
            nombre = os.path.basename(archivo) if archivo else None

        self.assertEqual((nombre, parcial), ("engendro.rar", False))
        self.assertEqual(sesion.pedidos, [pagina, directo])


if __name__ == "__main__":
    unittest.main()


class AnioDeLosTagsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.carpeta = Path(tmp.name)

    def test_gana_el_anio_que_mas_temas_traen_y_se_ignora_lo_que_no_es_audio(self):
        tags = {"01.flac": {"year": "2010"}, "02.mp3": {"DATE": "2007-05-01"}, "03.mp3": {"DATE": "2007"},
                "cover.jpg": {"date": "2010"}, "info.txt": {"date": "2010"}}
        for nombre in tags:
            (self.carpeta / nombre).write_bytes(b"x")

        anio = blogs.anio_de_los_tags(self.carpeta, leer_tags=lambda archivo: tags[archivo.name])

        self.assertEqual(anio, "2007")

    def test_sin_un_anio_valido_en_los_tags_no_hay_anio(self):
        (self.carpeta / "01.mp3").write_bytes(b"x")
        (self.carpeta / "02.mp3").write_bytes(b"x")
        # 2099 matches the year pattern but is out of range; in "CD12007" the 2007 is glued to other digits.
        tags = {"01.mp3": {"date": "2099"}, "02.mp3": {"date": "CD12007"}}

        self.assertEqual(blogs.anio_de_los_tags(self.carpeta, leer_tags=lambda a: tags[a.name]), "")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "hace falta ffmpeg")
    def test_lee_el_anio_de_temas_reales_mp3_y_ogg(self):
        # el ogg guarda los tags en el stream, no en el contenedor: los dos tienen que contar
        for nombre, anio in (("01.mp3", "1998"), ("02.ogg", "2004"), ("03.ogg", "2004")):
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=d=0.2", "-metadata",
                            f"date={anio}", str(self.carpeta / nombre)], check=True)

        self.assertEqual(blogs.anio_de_los_tags(self.carpeta / ""), "2004")
