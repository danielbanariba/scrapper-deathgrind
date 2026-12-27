"""
Da like, solo y despacio, a los posts de DeathGrind de los álbumes que ya están en el canal,
para juntar créditos de descarga (cada like suma 1).

Hace lo mismo que el botón 👍 de la página: `POST /api/posts/{id}/likes` con la sesión del
scraper. El token CSRF es el de `window.__USER_DATA__` de la página con la sesión iniciada; el
de la cookie recibe 419.

Ritmo: una pausa al azar de PAUSA_MIN_S a PAUSA_MAX_S segundos entre un like y el siguiente, y
como mucho TOPE_POR_DIA likes por día, contando los que ya anotó hoy otra corrida. Nunca quita un
like. Ante un 429 espera y repite; ante un 401 o un 419 inicia sesión de nuevo, pocas veces; ante
cualquier otra respuesta para y sale con código 1, para que el servicio quede fallido y se vea.

Comparte con scripts/likes_a_mano.py la lista de posts y data/likes_dados.txt (origen "api").

Uso, desde la raíz del repo (lee el .env de la carpeta actual):
    env/bin/python scripts/likes_automaticos.py [--tope N]
"""
import argparse
import fcntl
import random
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))

import likes_a_mano as manual  # noqa: E402
from modules.utils import token_csrf_de_la_pagina  # noqa: E402

TOPE_POR_DIA = 150
PAUSA_MIN_S = 45
PAUSA_MAX_S = 120
PAUSA_LECTURA_S = 3  # entre la lectura de un post y la del siguiente
PAUSA_429_S = 60
PAUSA_429_MAX_S = 900
MAX_429_SEGUIDOS = 6
MAX_RENOVACIONES = 3  # logins de más por corrida: varios seguidos bloquean la cuenta
ORIGEN = "api"


class Parar(Exception):
    """El sitio respondió algo que no conviene insistir."""


def likes_de_hoy():
    """Likes que anotó hoy este script, en esta corrida o en otra."""
    if not manual.LIKES_FILE.exists():
        return 0
    hoy = f"{datetime.now():%Y-%m-%d}"
    cuenta = 0
    for linea in manual.LIKES_FILE.read_text(encoding="utf-8").splitlines():
        if not linea or linea.startswith("#"):
            continue
        partes = linea.rsplit("|", 2)  # el álbum puede tener "|"
        if len(partes) == 3 and partes[1] == ORIGEN and partes[2].startswith(hoy):
            cuenta += 1
    return cuenta


def poner_token(sesion):
    """Pone en la sesión el token CSRF de la página con la sesión iniciada."""
    try:
        html = sesion.get(manual.BASE_URL, headers={"Accept": "text/html"}, timeout=30).text
    except requests.RequestException as exc:
        raise Parar(f"No pude abrir la página para leer el token: {exc}") from exc
    sesion.headers["x-csrf-token"] = token_csrf_de_la_pagina(sesion, html)


def sesion_nueva():
    """(sesión, usuario): login, y el token CSRF de la página para poder dar likes."""
    sesion = manual.crear_sesion_autenticada()
    usuario = manual.usuario_de_la_sesion(sesion)
    if not usuario:
        raise Parar("La sesión del scraper no tiene usuario: revisa DEATHGRIND_EMAIL y DEATHGRIND_PASSWORD")
    poner_token(sesion)
    return sesion, usuario


def mensaje_de_error(respuesta):
    try:
        cuerpo = respuesta.json()
    except ValueError:
        return ""
    if isinstance(cuerpo, dict):
        return str(cuerpo.get("errorCode") or cuerpo.get("error") or "")
    return ""


class Liker:
    def __init__(self):
        self.sesion, self.usuario = sesion_nueva()
        self.renovaciones = 0
        self.seguidos_429 = 0

    def esperar_429(self):
        self.seguidos_429 += 1
        if self.seguidos_429 > MAX_429_SEGUIDOS:
            raise Parar(f"DeathGrind sigue pidiendo bajar el ritmo después de {MAX_429_SEGUIDOS} esperas")
        espera = min(PAUSA_429_S * 2 ** (self.seguidos_429 - 1), PAUSA_429_MAX_S)
        print(f"   ⏳ DeathGrind pide bajar el ritmo: espero {espera} s", flush=True)
        time.sleep(espera)

    def renovar(self, status):
        self.renovaciones += 1
        if self.renovaciones > MAX_RENOVACIONES:
            raise Parar(f"La sesión vence otra vez (status {status}) después de {MAX_RENOVACIONES} logins")
        print(f"   🔑 Status {status}: inicio sesión de nuevo", flush=True)
        self.sesion, self.usuario = sesion_nueva()

    def leer(self, post_id):
        """(status, tiene_like), repitiendo tras un 429."""
        while True:
            status, con_like = manual.estado_del_post(self.sesion, post_id)
            if status != 429:
                self.seguidos_429 = 0
                return status, con_like
            self.esperar_429()

    def dar_like(self, post_id):
        """Los créditos de descarga que devuelve el sitio tras el like."""
        while True:
            try:
                respuesta = self.sesion.post(
                    f"{manual.API_URL}/posts/{post_id}/likes", json={"reaction": manual.LIKE}, timeout=30)
            except requests.RequestException as exc:
                raise Parar(f"Sin respuesta al dar like al post {post_id}: {exc}") from exc
            if respuesta.status_code in (200, 201):
                self.seguidos_429 = 0
                try:
                    return respuesta.json().get("downloadCredits")
                except (ValueError, AttributeError):
                    return None
            if respuesta.status_code == 429:
                self.esperar_429()
            elif respuesta.status_code in (401, 419):
                self.renovar(respuesta.status_code)
            else:
                raise Parar(f"El like al post {post_id} recibió {respuesta.status_code} "
                            f"{mensaje_de_error(respuesta)}".rstrip())


def correr(tope):
    """0 si terminó o llegó al tope del día; 1 si paró por una respuesta del sitio."""
    manual.cargar_env()
    anotados = manual.likes_anotados()
    faltan = [post for post in manual.posts_publicados() if post[0] not in anotados]
    hoy = likes_de_hoy()
    cupo = tope - hoy
    print(f"{len(faltan)} posts del canal sin like; hoy van {hoy} de {tope}.", flush=True)
    if not faltan or cupo <= 0:
        return 0
    dados = ya_estaban = 0
    try:
        liker = Liker()
        print(f"Créditos de descarga: {manual.creditos(liker.sesion, liker.usuario)}", flush=True)
        for post_id, banda, album in faltan:
            if dados >= cupo:
                print(f"Tope del día: {tope} likes.", flush=True)
                break
            status, con_like = liker.leer(post_id)
            if status == 404:
                continue
            if con_like:
                manual.anotar_like(post_id, banda, album, "ya_estaba")
                ya_estaban += 1
                time.sleep(PAUSA_LECTURA_S)
                continue
            if status != 200:
                print(f"   ⚠️  No pude leer el post {post_id} (status {status}): lo dejo para otra vez", flush=True)
                time.sleep(PAUSA_LECTURA_S)
                continue
            if dados:
                time.sleep(random.uniform(PAUSA_MIN_S, PAUSA_MAX_S))
            creditos = liker.dar_like(post_id)
            manual.anotar_like(post_id, banda, album, ORIGEN)
            dados += 1
            print(f"👍 {dados}/{cupo} · post {post_id} · créditos {creditos}", flush=True)
        else:
            print("✓ No quedan posts por revisar.", flush=True)
    except Parar as motivo:
        print(f"⛔ {motivo}", flush=True)
        return 1
    finally:
        print(f"Likes nuevos: {dados}; ya estaban: {ya_estaban}.", flush=True)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0].strip())
    parser.add_argument("--tope", type=int, default=TOPE_POR_DIA,
                        help=f"likes por día como mucho (por defecto {TOPE_POR_DIA})")
    args = parser.parse_args(argv)
    candado = manual.LIKES_FILE.with_name(".likes_automaticos.lock")
    candado.parent.mkdir(parents=True, exist_ok=True)
    with open(candado, "w", encoding="utf-8") as archivo:
        try:
            fcntl.flock(archivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Ya hay otra corrida dando likes.", flush=True)
            return 0
        return correr(args.tope)


if __name__ == "__main__":
    sys.exit(main())
