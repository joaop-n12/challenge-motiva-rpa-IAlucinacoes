"""Abre o livro do turno (PDF digitado, PDF escaneado ou foto) e prepara o conteúdo para a IA.

O que sai daqui vai para a IA:
- PDF com texto → o texto extraído (mais barato e preciso que imagem);
- PDF escaneado (sem texto) → o próprio PDF, em base64, como arquivo;
- foto → JPEG reduzido (lado maior 1600 px), em base64.
"""

from __future__ import annotations

import base64
import io
import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

EXT_IMAGEM = {".jpg", ".jpeg", ".png", ".webp"}
LADO_MAXIMO = 1600


class DocumentoInvalido(Exception):
    """Arquivo que não dá para usar (formato, tamanho ou conteúdo)."""


@dataclass
class Documento:
    caminho: Path
    tipo: str  # pdf | imagem
    texto: str = ""  # texto extraído do PDF
    base64: str = ""  # PDF escaneado ou imagem
    mime: str = ""

    @property
    def tem_texto(self) -> bool:
        return len(self.texto.strip()) >= 40


def validar_arquivo(caminho: Path, extensoes: list[str], tamanho_maximo_mb: float) -> None:
    caminho = Path(caminho)
    if not caminho.exists():
        raise DocumentoInvalido(f"Arquivo não encontrado: {caminho.name}")
    if caminho.suffix.lower() not in extensoes:
        raise DocumentoInvalido(
            f"Formato {caminho.suffix or 'sem extensão'} não aceito. Envie {', '.join(extensoes)}."
        )
    tamanho = caminho.stat().st_size
    if tamanho == 0:
        raise DocumentoInvalido("O arquivo está vazio.")
    if tamanho > tamanho_maximo_mb * 1024 * 1024:
        raise DocumentoInvalido(f"Arquivo maior que {tamanho_maximo_mb:g} MB.")


def ler_pdf(caminho: Path) -> Documento:
    from pypdf import PdfReader

    try:
        leitor = PdfReader(str(caminho))
        paginas = [p.extract_text() or "" for p in leitor.pages]
        campos = leitor.get_fields() or {}
    except Exception as exc:
        raise DocumentoInvalido(f"PDF ilegível ou corrompido ({exc}).") from exc
    texto = "\n".join(paginas).strip()
    preenchidos = [f"{k}: {v.get('/V')}" for k, v in campos.items() if v.get("/V")]
    if preenchidos:
        texto += "\n\nCAMPOS DO FORMULÁRIO:\n" + "\n".join(preenchidos)
    doc = Documento(Path(caminho), "pdf", texto=texto, mime="application/pdf")
    if not doc.tem_texto:  # PDF escaneado: vai como arquivo para a IA ler a imagem
        doc.base64 = base64.b64encode(Path(caminho).read_bytes()).decode()
    return doc


def ler_imagem(caminho: Path) -> Documento:
    from PIL import Image, ImageOps

    try:
        with Image.open(caminho) as img:
            img = ImageOps.exif_transpose(img).convert("RGB")
            img.thumbnail((LADO_MAXIMO, LADO_MAXIMO))
            buffer = io.BytesIO()
            img.save(buffer, format="JPEG", quality=85)
    except Exception as exc:
        raise DocumentoInvalido(f"Imagem ilegível ou corrompida ({exc}).") from exc
    return Documento(Path(caminho), "imagem", base64=base64.b64encode(buffer.getvalue()).decode(), mime="image/jpeg")


def ler_documento(caminho: Path) -> Documento:
    caminho = Path(caminho)
    if caminho.suffix.lower() == ".pdf":
        return ler_pdf(caminho)
    if caminho.suffix.lower() in EXT_IMAGEM:
        return ler_imagem(caminho)
    raise DocumentoInvalido(f"Formato {caminho.suffix} não aceito.")
