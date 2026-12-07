#!/usr/bin/env python3
"""
atualizar-pecas.py — Gerador e otimizador automático do Moodboard (Store Goiás • Gênese Digital)

Como usar:
1. Coloque suas imagens (.jpg, .jpeg, .png, .webp) ou vídeos (.mp4) dentro da pasta `pecas/`.
2. Execute:
       python atualizar-pecas.py
3. O script gera versões leves otimizadas para web na pasta `pecas-web/` (sem alterar seus
   arquivos originais em `pecas/`) e atualiza `pecas.js` automaticamente com `window.PECAS_MOODBOARD`.
"""

from __future__ import annotations

import json
import re
import shutil
import struct
import unicodedata
from collections import Counter
from pathlib import Path

try:
    from PIL import Image, ImageOps
except ImportError:
    Image = None
    ImageOps = None

try:
    import cv2
except ImportError:
    cv2 = None

BASE_DIR = Path(__file__).resolve().parent
PECAS_DIR = BASE_DIR / "pecas"
WEB_DIR = BASE_DIR / "pecas-web"
OUTPUT_FILE = BASE_DIR / "pecas.js"

EXTENSOES_IMAGEM = {".jpg", ".jpeg", ".png", ".webp"}
EXTENSOES_VIDEO = {".mp4", ".webm"}
MAX_WEB_WIDTH = 1280
WEBP_QUALITY = 86


def slugify(texto: str) -> str:
    norm = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", norm.lower()).strip("-")
    return slug or "peca"


def ler_dimensoes_imagem_stdlib(caminho: Path) -> tuple[int, int] | None:
    try:
        with caminho.open("rb") as f:
            head = f.read(32)
            if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n":
                w, h = struct.unpack(">II", head[16:24])
                return int(w), int(h)
            if len(head) >= 30 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                chunk = head[12:16]
                if chunk == b"VP8X":
                    return 1 + int.from_bytes(head[24:27], "little"), 1 + int.from_bytes(head[27:30], "little")
                if chunk == b"VP8 ":
                    w, h = struct.unpack("<HH", head[26:30])
                    return w & 0x3FFF, h & 0x3FFF
                if chunk == b"VP8L":
                    b0, b1, b2, b3 = head[21:25]
                    return 1 + (((b1 & 0x3F) << 8) | b0), 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
            if head[:2] == b"\xff\xd8":
                f.seek(2)
                while True:
                    m = f.read(1)
                    if not m:
                        break
                    if m != b"\xff":
                        continue
                    marker = f.read(1)
                    while marker == b"\xff":
                        marker = f.read(1)
                    if not marker:
                        break
                    code = marker[0]
                    if code in (0xD8, 0xD9, 0x01) or (0xD0 <= code <= 0xD7):
                        continue
                    size_bytes = f.read(2)
                    if len(size_bytes) < 2:
                        break
                    seg_len = struct.unpack(">H", size_bytes)[0]
                    if code in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                        sof = f.read(5)
                        if len(sof) == 5:
                            h, w = struct.unpack(">HH", sof[1:5])
                            return int(w), int(h)
                        break
                    f.seek(max(seg_len - 2, 0), 1)
    except OSError:
        return None
    return None


def detectar_proporcao(w: int | None, h: int | None) -> str:
    if not w or not h:
        return "4:5"
    ratio = w / h
    if abs(ratio - (9 / 16)) < 0.08:
        return "9:16"
    if abs(ratio - (3 / 4)) < 0.06 or abs(ratio - (4 / 5)) < 0.08:
        return "4:5"
    if abs(ratio - 1.0) < 0.08:
        return "1:1"
    if abs(ratio - (16 / 9)) < 0.12:
        return "16:9"
    return "9:16" if h > w * 1.4 else "4:5"


def detectar_categoria(nome_arquivo: str, w: int | None, h: int | None, eh_video: bool) -> str:
    if eh_video:
        return "Reels"
    lower = nome_arquivo.lower()
    if re.match(r"^(stories|story|st)[-_ ]", lower):
        return "Stories"
    if re.match(r"^(feed|foto|fotos|produto|produtos|imagem|capa|catalogo)[-_ ]", lower):
        return "Feed / Fotos"
    if w and h and (h / w) >= 1.45:
        return "Stories"
    return "Feed / Fotos"


def limpar_base_nome(stem: str) -> str:
    return re.sub(r"\s*\(\d+\)\s*$", "", stem).strip()


def formatar_titulo(stem_limpo: str, indice_grupo: int | None = None) -> str:
    palavras_minusculas = {"de", "da", "do", "das", "dos", "em", "na", "no", "para", "e", "com"}
    siglas = {"3d": "3D", "bw": "BW", "vip": "VIP", "go": "GO"}
    limpo = re.sub(r"[-_]+", " ", stem_limpo).strip()
    limpo = re.sub(r"\s+", " ", limpo)
    tokens = limpo.split()
    resultado = []
    for i, token in enumerate(tokens):
        low = token.lower()
        if low in siglas:
            resultado.append(siglas[low])
        elif i > 0 and low in palavras_minusculas:
            resultado.append(low)
        elif low == "reels":
            resultado.append("Vídeo Reels")
        elif low == "stories":
            resultado.append("Stories")
        else:
            resultado.append(token.capitalize())
    titulo = " ".join(resultado)
    if indice_grupo is not None:
        titulo = f"{titulo} {indice_grupo:02d}"
    return titulo


def chave_ordenacao_natural(caminho: Path) -> list[int | str]:
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", caminho.name)]


def otimizar_imagem(origem: Path, destino_webp: Path) -> tuple[int, int]:
    if Image is None:
        shutil.copy2(origem, destino_webp)
        dims = ler_dimensoes_imagem_stdlib(origem) or (800, 1000)
        return dims

    with Image.open(origem) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGB")
        w, h = im.size
        if w > MAX_WEB_WIDTH:
            novo_h = max(1, round(h * (MAX_WEB_WIDTH / w)))
            im = im.resize((MAX_WEB_WIDTH, novo_h), Image.Resampling.LANCZOS)
            w, h = im.size
        im.save(destino_webp, "WEBP", quality=WEBP_QUALITY, method=6)
        return w, h


def processar_video(origem: Path, slug: str) -> tuple[str, str | None, int, int]:
    destino_video = WEB_DIR / f"{slug}{origem.suffix.lower()}"
    if not destino_video.exists() or destino_video.stat().st_size != origem.stat().st_size:
        shutil.copy2(origem, destino_video)

    w, h = 1080, 1920
    poster_rel = None

    if cv2 is not None and Image is not None:
        cap = cv2.VideoCapture(str(origem))
        if cap.isOpened():
            vw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or w
            vh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or h
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
            w, h = vw, vh
            # Captura frame por volta de 18% do vídeo para evitar fade-in inicial escuro
            target_frame = min(max(int(total_frames * 0.18), 10), max(total_frames - 1, 0)) if total_frames > 0 else 0
            if target_frame > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, target_frame)
            ok, frame = cap.read()
            if not ok:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame = cap.read()
            if ok and frame is not None:
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                im = Image.fromarray(rgb)
                if im.width > MAX_WEB_WIDTH:
                    novo_h = max(1, round(im.height * (MAX_WEB_WIDTH / im.width)))
                    im = im.resize((MAX_WEB_WIDTH, novo_h), Image.Resampling.LANCZOS)
                poster_path = WEB_DIR / f"{slug}-poster.webp"
                im.save(poster_path, "WEBP", quality=WEBP_QUALITY, method=6)
                poster_rel = f"pecas-web/{poster_path.name}"
        cap.release()

    return f"pecas-web/{destino_video.name}", poster_rel, w, h


def main() -> None:
    PECAS_DIR.mkdir(parents=True, exist_ok=True)
    WEB_DIR.mkdir(parents=True, exist_ok=True)

    arquivos = [
        p for p in PECAS_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in (EXTENSOES_IMAGEM | EXTENSOES_VIDEO)
    ]
    arquivos.sort(key=chave_ordenacao_natural)

    # Limpa arquivos antigos de pecas-web que não correspondem mais a pecas/
    arquivos_gerados: set[str] = set()

    # Conta quantas vezes cada nome-base aparece (para numerar duplicatas reais como imagem 3d 01/02/03)
    contagem_bases = Counter(limpar_base_nome(p.stem).lower() for p in arquivos)
    indice_por_base: dict[str, int] = {}

    itens = []
    for idx, arquivo in enumerate(arquivos, start=1):
        eh_video = arquivo.suffix.lower() in EXTENSOES_VIDEO
        base_limpa = limpar_base_nome(arquivo.stem)
        base_key = base_limpa.lower()

        if contagem_bases[base_key] > 1:
            indice_por_base[base_key] = indice_por_base.get(base_key, 0) + 1
            indice_grupo = indice_por_base[base_key]
            slug = slugify(f"{base_limpa}-{indice_grupo:02d}")
        else:
            indice_grupo = None
            slug = slugify(base_limpa)

        titulo = formatar_titulo(base_limpa, indice_grupo)

        if eh_video:
            arquivo_rel, poster_rel, w, h = processar_video(arquivo, slug)
            arquivos_gerados.add(Path(arquivo_rel).name)
            if poster_rel:
                arquivos_gerados.add(Path(poster_rel).name)
            categoria = detectar_categoria(arquivo.name, w, h, eh_video=True)
            proporcao = detectar_proporcao(w, h)
            itens.append(
                {
                    "id": f"peca-{idx:02d}",
                    "tipo": "video",
                    "arquivo": arquivo_rel,
                    "poster": poster_rel,
                    "titulo": titulo,
                    "categoria": categoria,
                    "proporcao": proporcao,
                    "largura": w,
                    "altura": h,
                }
            )
        else:
            ext_saida = ".webp" if Image is not None else arquivo.suffix.lower()
            destino = WEB_DIR / f"{slug}{ext_saida}"
            w, h = otimizar_imagem(arquivo, destino)
            arquivos_gerados.add(destino.name)
            categoria = detectar_categoria(arquivo.name, w, h, eh_video=False)
            proporcao = detectar_proporcao(w, h)
            itens.append(
                {
                    "id": f"peca-{idx:02d}",
                    "tipo": "imagem",
                    "arquivo": f"pecas-web/{destino.name}",
                    "titulo": titulo,
                    "categoria": categoria,
                    "proporcao": proporcao,
                    "largura": w,
                    "altura": h,
                }
            )

    # Remove sobras antigas em pecas-web/
    for existente in WEB_DIR.iterdir():
        if existente.is_file() and existente.name not in arquivos_gerados:
            existente.unlink()

    conteudo_js = (
        "// Arquivo gerado automaticamente por atualizar-pecas.py\n"
        "// Para atualizar após adicionar ou remover arquivos em `pecas/`, execute:\n"
        "//   python atualizar-pecas.py\n"
        "window.PECAS_MOODBOARD = "
        + json.dumps(itens, ensure_ascii=False, indent=2)
        + ";\n"
    )

    OUTPUT_FILE.write_text(conteudo_js, encoding="utf-8")
    total_kb = sum(p.stat().st_size for p in WEB_DIR.iterdir() if p.is_file()) / 1024
    print(f"OK! {len(itens)} peça(s) processada(s) em pecas-web/ ({total_kb/1024:.2f} MB total) e indexadas em {OUTPUT_FILE.name}.")


if __name__ == "__main__":
    main()
