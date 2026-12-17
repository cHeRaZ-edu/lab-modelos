#!/usr/bin/env python3
"""Genera las imágenes de la suite de visión (contenido conocido = calificación exacta).
Uso: python3 imagenes/generar.py   (necesita Pillow; las PNG ya vienen en el repo)
"""
import os
import random
from PIL import Image, ImageDraw, ImageFont

AQUI = os.path.dirname(os.path.abspath(__file__))


def fuente(t, negrita=False):
    for ruta in (f"/usr/share/fonts/truetype/dejavu/DejaVuSans{'-Bold' if negrita else ''}.ttf",
                 "/usr/share/fonts/TTF/DejaVuSans.ttf"):
        if os.path.exists(ruta):
            return ImageFont.truetype(ruta, t)
    return ImageFont.load_default(size=t)


def factura():
    im = Image.new("RGB", (640, 420), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([20, 20, 620, 400], outline="black", width=2)
    d.text((40, 40), "FERRETERÍA DEL NORTE S.A. DE C.V.", font=fuente(22, True), fill="black")
    d.text((40, 90), "FACTURA No. 4827", font=fuente(26, True), fill="black")
    d.text((40, 140), "Cliente: Construcciones Garza", font=fuente(20), fill="black")
    d.text((40, 175), "Fecha: 09/12/2026", font=fuente(20), fill="black")
    d.line([40, 215, 600, 215], fill="gray", width=1)
    d.text((40, 230), "12 x Caja tornillos 3/8        $540.00", font=fuente(18), fill="black")
    d.text((40, 260), "5 x Rollo cable cal. 12        $810.00", font=fuente(18), fill="black")
    d.line([40, 300, 600, 300], fill="gray", width=1)
    d.text((40, 320), "TOTAL: $1,350.00", font=fuente(28, True), fill="black")
    im.save(os.path.join(AQUI, "factura.png"))


def figuras():
    rnd = random.Random(11)
    im = Image.new("RGB", (640, 480), "white")
    d = ImageDraw.Draw(im)
    celdas = [(x, y) for x in range(5) for y in range(4)]
    rnd.shuffle(celdas)
    formas = ["circulo"] * 5 + ["cuadrado"] * 3 + ["triangulo"] * 2
    for forma, (cx, cy) in zip(formas, celdas):
        x, y = 30 + cx * 120 + rnd.randint(0, 20), 25 + cy * 115 + rnd.randint(0, 15)
        if forma == "circulo":
            d.ellipse([x, y, x + 70, y + 70], fill=(220, 40, 40))
        elif forma == "cuadrado":
            d.rectangle([x, y, x + 70, y + 70], fill=(40, 80, 220))
        else:
            d.polygon([(x + 35, y), (x, y + 70), (x + 70, y + 70)], fill=(40, 170, 70))
    im.save(os.path.join(AQUI, "figuras.png"))


def hud():
    im = Image.new("RGB", (800, 450), (34, 52, 40))
    d = ImageDraw.Draw(im)
    for i in range(0, 800, 40):                       # "terreno" de fondo
        d.line([i, 300, i + 60, 450], fill=(46, 70, 52), width=3)
    d.rounded_rectangle([20, 20, 380, 120], 12, fill=(15, 15, 20))
    d.text((40, 30), "Nivel 14", font=fuente(24, True), fill=(240, 220, 120))
    d.rectangle([40, 70, 340, 95], fill=(60, 20, 20))
    d.rectangle([40, 70, 40 + int(300 * 0.72), 95], fill=(210, 40, 40))
    d.text((150, 72), "HP 72/100", font=fuente(18, True), fill="white")
    d.rounded_rectangle([600, 20, 780, 70], 10, fill=(15, 15, 20))
    d.text((615, 32), "Oro: 2,380", font=fuente(22, True), fill=(250, 200, 60))
    d.ellipse([520, 230, 640, 330], fill=(120, 60, 140))   # "monstruo"
    d.text((500, 340), "Gran Jaggi", font=fuente(20, True), fill="white")
    im.save(os.path.join(AQUI, "hud.png"))


def grafica():
    im = Image.new("RGB", (640, 420), "white")
    d = ImageDraw.Draw(im)
    d.text((170, 15), "Ventas por mes (miles)", font=fuente(22, True), fill="black")
    d.line([60, 360, 600, 360], fill="black", width=2)
    d.line([60, 60, 60, 360], fill="black", width=2)
    datos = [("Ene", 40), ("Feb", 75), ("Mar", 25), ("Abr", 60)]
    for i, (mes, v) in enumerate(datos):
        x = 100 + i * 125
        d.rectangle([x, 360 - v * 3.6, x + 70, 360], fill=(70, 130, 200))
        d.text((x + 15, 370), mes, font=fuente(20), fill="black")
    im.save(os.path.join(AQUI, "grafica.png"))


if __name__ == "__main__":
    factura(); figuras(); hud(); grafica()
    print("imágenes generadas en", AQUI)
