#!/usr/bin/env python3
"""
Baja los discos de los blogs hondureños de metal y rock a la cola de click-auto-editor.

Raspa los feeds JSON públicos de https://metalhonduras.blogspot.com/ y
https://honduraspaisdelrock.blogspot.com/, escribe el catálogo de cada post en
data/blogs_honduras.json (con la decisión y el motivo) y baja los discos de sus links de
Mediafire con la misma descarga, extracción y organización del resto del scraper.

Nunca baja dos veces el mismo post (data/descargados.txt), ni un álbum ya publicado o en la
cola, ni una banda de la lista negra de click-auto-editor.

Uso:
    python descargar_blogs.py --solo-catalogo        # escribe el catálogo y no baja nada
    python descargar_blogs.py --limite 3             # baja como mucho 3 releases
    python descargar_blogs.py --blog metalhonduras   # un solo blog
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from modules import blogs


def _entero_positivo(texto):
    try:
        valor = int(texto)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{texto!r} no es un número entero")
    if valor < 1:
        raise argparse.ArgumentTypeError("tiene que ser 1 o más")
    return valor


def main(argv=None):
    parser = argparse.ArgumentParser(description="Baja los discos de los blogs hondureños a la cola")
    parser.add_argument("--solo-catalogo", action="store_true",
                        help="escribe data/blogs_honduras.json y no baja nada")
    parser.add_argument("--limite", type=_entero_positivo, default=None, metavar="N",
                        help="baja como mucho N releases")
    parser.add_argument("--blog", choices=sorted(blogs.BLOGS), default=None,
                        help="solo este blog (por defecto, los dos)")
    args = parser.parse_args(argv)
    return blogs.ejecutar(
        blogs_elegidos=[args.blog] if args.blog else None,
        solo_catalogo=args.solo_catalogo,
        limite=args.limite,
    )


if __name__ == "__main__":
    sys.exit(main())
