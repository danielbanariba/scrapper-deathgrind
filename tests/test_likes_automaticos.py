"""likes_automaticos against a fake site: no test logs in or likes a real post."""

import contextlib
import fcntl
import importlib.util
import io
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("likes_automaticos", RAIZ / "scripts" / "likes_automaticos.py")
auto = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(auto)

PAGINA = '<script>window.__USER_DATA__ = {"userId": 7, "csrfToken": "token-de-la-pagina"}</script>'


class _Respuesta:
    def __init__(self, status_code, cuerpo=None, text=""):
        self.status_code = status_code
        self.cuerpo = cuerpo
        self.text = text

    def json(self):
        if self.cuerpo is None:
            raise ValueError("no es JSON")
        return self.cuerpo


class _Cookies(dict):
    def get_dict(self):
        return dict(self)


class _Sitio:
    """The site: which posts already carry the like, which are deleted, and what each like answers."""

    def __init__(self, con_like=(), borrados=(), respuestas_al_like=()):
        self.con_like = set(con_like)
        self.borrados = set(borrados)
        self.respuestas_al_like = list(respuestas_al_like)
        self.likes = []  # (post_id, body, x-csrf-token)
        self.logins = 0

    def sesion(self):
        self.logins += 1
        return _Sesion(self)


class _Sesion:
    def __init__(self, sitio):
        self.sitio = sitio
        self.headers = {"x-csrf-token": "token-de-la-cookie"}
        self.cookies = _Cookies(csrfToken="token-de-la-cookie")

    def get(self, url, **kwargs):
        if url == auto.manual.BASE_URL:
            return _Respuesta(200, text=PAGINA)
        if url.startswith(f"{auto.manual.API_URL}/users/"):
            return _Respuesta(200, {"profile": {"downloadCredits": 0}})
        post_id = url.rsplit("/", 1)[1]
        if post_id in self.sitio.borrados:
            return _Respuesta(200, {"isDeleted": True})
        reacciones = [{"emoji": "👍"}] if post_id in self.sitio.con_like else []
        return _Respuesta(200, {"post": {"myReactions": reacciones}})

    def post(self, url, json=None, **kwargs):
        prefijo, sufijo = f"{auto.manual.API_URL}/posts/", "/likes"
        assert url.startswith(prefijo) and url.endswith(sufijo), url
        post_id = url[len(prefijo):-len(sufijo)]
        self.sitio.likes.append((post_id, json, self.headers.get("x-csrf-token")))
        if self.sitio.respuestas_al_like:
            return self.sitio.respuestas_al_like.pop(0)
        self.sitio.con_like.add(post_id)
        return _Respuesta(201, {"downloadCredits": len(self.sitio.likes), "reaction": "👍"})

    def delete(self, url, **kwargs):
        raise AssertionError("the script never removes a like")


def _posts(*ids):
    return [(post_id, f"Banda {post_id}", f"Album {post_id}") for post_id in ids]


class LikesAutomaticos(unittest.TestCase):
    def setUp(self):
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.likes_file = Path(carpeta.name) / "likes_dados.txt"
        self.dormidas = []

    def correr(self, sitio, posts, tope=10):
        """Runs main() against `sitio`; returns (exit code, stdout)."""
        salida = io.StringIO()
        with contextlib.ExitStack() as pila:
            pila.enter_context(mock.patch.object(auto.manual, "LIKES_FILE", self.likes_file))
            pila.enter_context(mock.patch.object(auto.manual, "cargar_env"))
            pila.enter_context(mock.patch.object(auto.manual, "posts_publicados", return_value=posts))
            pila.enter_context(mock.patch.object(auto.manual, "crear_sesion_autenticada", sitio.sesion))
            pila.enter_context(mock.patch.object(auto.time, "sleep", self.dormidas.append))
            pila.enter_context(contextlib.redirect_stdout(salida))
            codigo = auto.main(["--tope", str(tope)])
        return codigo, salida.getvalue()

    def anotados(self):
        if not self.likes_file.exists():
            return []
        return [linea.split("|") for linea in self.likes_file.read_text(encoding="utf-8").splitlines()
                if linea and not linea.startswith("#")]

    def test_da_like_como_el_boton_con_el_token_de_la_pagina_y_lo_anota_como_api(self):
        self.likes_file.write_text("1|Banda 1|Album 1|ventana|2026-11-24 16:43\n", encoding="utf-8")
        sitio = _Sitio()

        codigo, salida = self.correr(sitio, _posts("1", "2", "3"))

        self.assertEqual(codigo, 0)
        self.assertEqual(sitio.likes, [("2", {"reaction": "👍"}, "token-de-la-pagina"),
                                       ("3", {"reaction": "👍"}, "token-de-la-pagina")])
        self.assertEqual([(fila[0], fila[3]) for fila in self.anotados()], [("1", "ventana"), ("2", "api"), ("3", "api")])
        self.assertIn("👍 2/10 · post 3 · créditos 2", salida)

    def test_no_pasa_del_tope_del_dia_contando_los_likes_de_otra_corrida_de_hoy(self):
        hoy, ayer = datetime.now(), datetime.now() - timedelta(days=1)
        self.likes_file.write_text(
            f"10|B|A|api|{hoy:%Y-%m-%d} 08:00\n"
            f"11|B|A|B|api|{hoy:%Y-%m-%d} 09:00\n"  # an album with "|" in its name
            f"12|B|A|api|{ayer:%Y-%m-%d} 23:59\n"
            f"13|B|A|ventana|{hoy:%Y-%m-%d} 10:00\n",
            encoding="utf-8")
        sitio = _Sitio()

        codigo, salida = self.correr(sitio, _posts("1", "2", "3"), tope=3)

        self.assertEqual(codigo, 0)
        self.assertEqual([like[0] for like in sitio.likes], ["1"])
        self.assertIn("hoy van 2 de 3", salida)
        self.assertIn("Tope del día: 3 likes.", salida)

    def test_con_el_tope_del_dia_cumplido_no_inicia_sesion(self):
        self.likes_file.write_text(f"10|B|A|api|{datetime.now():%Y-%m-%d} 08:00\n", encoding="utf-8")
        sitio = _Sitio()

        codigo, _ = self.correr(sitio, _posts("1"), tope=1)

        self.assertEqual((codigo, sitio.logins, sitio.likes), (0, 0, []))

    def test_entre_un_like_y_el_siguiente_espera_una_pausa_larga_al_azar(self):
        sitio = _Sitio()

        self.correr(sitio, _posts("1", "2", "3"))

        largas = [segundos for segundos in self.dormidas if segundos >= auto.PAUSA_MIN_S]
        self.assertEqual(len(largas), 2, self.dormidas)
        for segundos in largas:
            self.assertLessEqual(segundos, auto.PAUSA_MAX_S)

    def test_un_post_que_ya_tenia_like_se_anota_sin_darlo_y_uno_borrado_se_salta_sin_gastar_el_tope(self):
        sitio = _Sitio(con_like={"1"}, borrados={"2"})

        codigo, _ = self.correr(sitio, _posts("1", "2", "3"), tope=1)

        self.assertEqual(codigo, 0)
        self.assertEqual([like[0] for like in sitio.likes], ["3"])
        self.assertEqual([(fila[0], fila[3]) for fila in self.anotados()], [("1", "ya_estaba"), ("3", "api")])

    def test_un_429_espera_y_repite_el_mismo_like(self):
        sitio = _Sitio(respuestas_al_like=[_Respuesta(429), _Respuesta(429)])

        codigo, _ = self.correr(sitio, _posts("1"))

        self.assertEqual(codigo, 0)
        self.assertEqual([like[0] for like in sitio.likes], ["1", "1", "1"])
        self.assertEqual(self.dormidas[:2], [auto.PAUSA_429_S, auto.PAUSA_429_S * 2])
        self.assertEqual([fila[0] for fila in self.anotados()], ["1"])

    def test_una_respuesta_inesperada_para_todo_y_sale_con_1(self):
        sitio = _Sitio(respuestas_al_like=[_Respuesta(403, {"errorCode": "ACCOUNT_BLOCKED"})])

        codigo, salida = self.correr(sitio, _posts("1", "2"))

        self.assertEqual(codigo, 1)
        self.assertEqual([like[0] for like in sitio.likes], ["1"])
        self.assertEqual(self.anotados(), [])
        self.assertIn("El like al post 1 recibió 403 ACCOUNT_BLOCKED", salida)

    def test_un_419_inicia_sesion_de_nuevo_y_repite_el_like(self):
        sitio = _Sitio(respuestas_al_like=[_Respuesta(419, {"error": "CSRF token mismatch"})])

        codigo, _ = self.correr(sitio, _posts("1"))

        self.assertEqual((codigo, sitio.logins), (0, 2))
        self.assertEqual([fila[0] for fila in self.anotados()], ["1"])

    def test_si_la_sesion_vence_cada_vez_para_sin_seguir_iniciando_sesion(self):
        sitio = _Sitio(respuestas_al_like=[_Respuesta(401)] * 20)

        codigo, salida = self.correr(sitio, _posts("1"))

        self.assertEqual((codigo, sitio.logins), (1, 1 + auto.MAX_RENOVACIONES))
        self.assertEqual(self.anotados(), [])
        self.assertIn("después de 3 logins", salida)

    def test_con_otra_corrida_en_marcha_no_da_likes(self):
        sitio = _Sitio()
        candado = self.likes_file.with_name(".likes_automaticos.lock")
        with open(candado, "w", encoding="utf-8") as otra:
            fcntl.flock(otra, fcntl.LOCK_EX | fcntl.LOCK_NB)
            codigo, salida = self.correr(sitio, _posts("1"))

        self.assertEqual((codigo, sitio.logins, sitio.likes), (0, 0, []))
        self.assertIn("Ya hay otra corrida dando likes.", salida)


if __name__ == "__main__":
    unittest.main()
