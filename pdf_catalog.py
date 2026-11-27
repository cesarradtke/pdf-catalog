#!/usr/bin/env python3
"""Gera um catálogo HTML de atos normativos em uma pasta pública do Google Drive."""

from __future__ import annotations

import argparse
import logging
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF
import gdown
from jinja2 import Environment, FileSystemLoader, select_autoescape

DRIVE_FOLDER_URL = "https://drive.google.com/drive/folders/{folder_id}"
LOG = logging.getLogger("pdf_catalog")


class CatalogError(Exception):
    """Erro esperado durante a geração do catálogo."""


def normalize_text(value: str) -> str:
    """Normaliza espaços e quebras de linha sem remover a estrutura de parágrafos."""
    value = value.replace("\x00", " ")
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in value.split("\n")]
    # Remove linhas vazias consecutivas, preservando separação entre parágrafos.
    result: list[str] = []
    blank = False
    for line in lines:
        if not line:
            if result and not blank:
                result.append("")
            blank = True
        else:
            result.append(line)
            blank = False
    return "\n".join(result).strip()


def compact_spaces(value: str) -> str:
    """Une linhas quebradas pelo layout do PDF em uma frase legível."""
    return re.sub(r"\s+", " ", value).strip()


def extract_resolution(text: str) -> str | None:
    """Localiza a identificação de resolução, portaria ou instrução normativa.

    Aceita INSTRUÇÃO NORMATIVA com ou sem acentuação.
    """
    # Aceita os três tipos de ato normativo e variações comuns de numeração.
    cabecalho = r"(?:RESOLUÇÃO|PORTARIA|INSTRU[CÇ][AÃ]O\s+NORMATIVA)"
    pattern = re.compile(
        cabecalho + r"\b[\s\S]{0,180}?"
        r"(?:N\s*[º°o.]?\s*)"
        r"(\d{1,6})\s*[,/º°\- ]{0,12}\s*(?:DE\s*)?"
        r"(\d{1,2}\s+DE\s+[A-ZÇÃÕÉÍÓÚ]+\s+DE\s+\d{4}|\d{4})?",
        re.IGNORECASE,
    )
    match = pattern.search(text)
    if not match:
        # Fallback para documentos que apresentam número sem marcador Nº.
        fallback = re.search(
            cabecalho + r"\b[^\n]{0,100}?\b\d{1,6}\s*(?:/|DE\s+)?\s*\d{4}",
            text,
            re.IGNORECASE,
        )
        return compact_spaces(fallback.group(0)) if fallback else None

    # Recupera o cabeçalho desde a expressão que identifica o ato normativo.
    start = match.start()
    end = match.end()
    snippet = text[start:end]
    return compact_spaces(snippet).rstrip(" ,;-")


def _is_structural_heading(value: str) -> bool:
    """Identifica títulos normativos que não devem ser tratados como ementa."""
    value = compact_spaces(value)
    return bool(re.match(
        r"^(?:CAP[IÍ]TULO\b|SE[CÇ][AÃ]O\b|T[IÍ]TULO\b|"
        r"(?:DO|DA|DOS|DAS)\s+\S+|ART(?:IGO)?\.?\s*\d+\s*[º°o]?)\b",
        value,
        flags=re.IGNORECASE,
    ))


def _clean_ementa(value: str) -> str | None:
    """Limpa um candidato a ementa e interrompe em assinaturas/elementos posteriores."""
    value = compact_spaces(value)
    if not value:
        return None

    # Não aceita como início um título de capítulo, seção, título ou artigo.
    if _is_structural_heading(value):
        return None

    stop = re.search(
        r"\b(?:RESOLVE|O\s+REITOR|A\s+REITORA|PUBLIQUE-SE|DÊ-SE\s+CIÊNCIA|"
        r"Gabinete\s+da\s+Reitoria|Pelotas?,?\s+\d)",
        value,
        flags=re.IGNORECASE,
    )
    if stop and stop.start() > 25:
        value = value[:stop.start()].strip()

    return value or None


def extract_ementa(
    text: str,
    text_blocks: list[tuple[float, float, float, float, str]] | None = None,
    page_width: float | None = None,
) -> str | None:
    """Extrai a ementa somente quando ela começa com uma expressão de ação.

    São aceitos textos iniciados por verbos típicos de ementas normativas,
    como "Aprova", "Institui", "Regulamenta", "Designa" e "Dispõe sobre".
    A busca começa depois da identificação completa retornada por
    extract_resolution(), nunca depois da palavra isolada que identifica o ato.
    """
    action_re = re.compile(
        r"\b(?:aprova|institui|regulamenta|regimento|designa|disp[oõ]e\s+sobre|"
        r"estabelece|altera|revoga|cria|define|fixa|determina)\b",
        re.IGNORECASE,
    )

    def starts_with_action(value: str) -> re.Match[str] | None:
        """Retorna a ação quando o bloco começa efetivamente por uma expressão aceita."""
        value = value.strip()
        # Permite apenas marcadores/pontuação antes do verbo; não aceita um
        # título de capítulo, artigo ou outro texto arbitrário como ementa.
        value = re.sub(r"^[\s:;,.–—-]+", "", value)
        return re.match(
            r"^(?:a\s+)?(?:aprova|institui|regulamenta|regimento|designa|"
            r"disp[oõ]e\s+sobre|estabelece|altera|revoga|cria|define|"
            r"fixa|determina)\b",
            value,
            flags=re.IGNORECASE,
        )

    def finish_candidate(value: str) -> str | None:
        value = compact_spaces(value)
        if not value or _is_structural_heading(value):
            return None
        # Não permite que o candidato contenha um título estrutural antes
        # da ação normativa.
        match = starts_with_action(value)
        if not match:
            return None
        value = value[match.start():]
        return _clean_ementa(value)

    resolution = extract_resolution(text)

    # 1. Estratégias baseadas na identificação do ato normativo. São independentes
    # da alternativa por RESOLVE, que é avaliada separadamente mais abaixo.
    if resolution:
        if text_blocks and page_width:
            ordered = sorted(text_blocks, key=lambda item: (item[1], item[0]))
            block_texts = [compact_spaces(block[4]) for block in ordered]
            block_ranges: list[tuple[int, int]] = []
            cursor = 0
            for index, value in enumerate(block_texts):
                block_ranges.append((cursor, cursor + len(value)))
                cursor += len(value) + (1 if index < len(block_texts) - 1 else 0)

            combined_blocks = "\n".join(block_texts)
            resolution_pattern = r"\s+".join(
                re.escape(part) for part in re.split(r"\s+", resolution.strip())
            )
            resolution_match = re.search(resolution_pattern, combined_blocks, re.IGNORECASE)

            if resolution_match:
                end_position = resolution_match.end()
                end_block_index = next(
                    (i for i, (begin, finish) in enumerate(block_ranges)
                     if begin < finish and begin < end_position <= finish),
                    None,
                )
                if end_block_index is not None:
                    candidates: list[str] = []

                    # Examina o restante do próprio bloco que contém o final do
                    # número/ano do ato normativo, se estiver deslocado à direita.
                    same_block_end = block_ranges[end_block_index][1]
                    same_block_tail = combined_blocks[end_position:same_block_end].strip()
                    if same_block_tail and ordered[end_block_index][0] >= page_width * 0.30:
                        candidate = finish_candidate(same_block_tail)
                        if candidate:
                            candidates.append(candidate)

                    # A partir daqui, só aceita blocos posteriores à identificação
                    # do ato normativo e alinhados/recuados à direita.
                    for x0, y0, x1, y1, block_text in ordered[end_block_index + 1:]:
                        if re.search(r"\bRESOLVE\b", block_text, re.IGNORECASE):
                            break
                        if _is_structural_heading(block_text):
                            continue
                        if x0 < page_width * 0.30:
                            if candidates:
                                break
                            continue

                        if not candidates:
                            candidate = finish_candidate(block_text)
                            if candidate:
                                candidates.append(candidate)
                        else:
                            # Depois de identificado o início da ementa, agrega
                            # linhas/blocos de continuação, sem aceitar novo título.
                            if starts_with_action(block_text) or _is_structural_heading(block_text):
                                break
                            candidates.append(compact_spaces(block_text))

                    if candidates:
                        result = _clean_ementa(" ".join(candidates))
                        if result:
                            return result

        # 2. Fallback textual: procura uma expressão de ação somente depois do
        # valor completo do ato normativo. O conteúdo termina antes de RESOLVE.
        resolution_pattern = r"\s+".join(
            re.escape(part) for part in re.split(r"\s+", resolution.strip())
        )
        resolution_match = re.search(resolution_pattern, text, re.IGNORECASE)
        if resolution_match:
            tail = text[resolution_match.end():]
            action_match = action_re.search(tail)
            if action_match:
                # Exige que antes do verbo haja apenas pontuação/espaço. Isso evita
                # capturar verbos que apareçam incidentalmente no corpo normativo.
                prefix = tail[:action_match.start()]
                if not prefix.strip(" \t\r\n:;,.–—-"):
                    candidate = tail[action_match.start():]
                    candidate = re.split(r"\bRESOLVE\b", candidate, maxsplit=1,
                                         flags=re.IGNORECASE)[0]
                    candidate = re.split(r"\n\s*\n", candidate, maxsplit=1)[0]
                    result = finish_candidate(candidate)
                    if result:
                        return result

    
    # 3. Alternativa independente (OR): procura o objeto da disposição
    # normativa após RESOLVE, inclusive dentro de artigos.

    resolve = re.search(r"\bRESOLVE\b\s*[:：]?", text, flags=re.IGNORECASE)

    if resolve:
        tail = text[resolve.end():]

        # Verbos que normalmente expressam o objeto principal do ato.
        # REVOGAR fica em segundo plano, pois frequentemente é uma
        # disposição acessória, como ocorre neste documento.
        preferred_actions = re.compile(
            r"^(?:A\s+)?(?:APROVAR|APROVA|INSTITUIR|INSTITUI|"
            r"REGULAMENTAR|REGULAMENTA|DESIGNAR|DESIGNA|"
            r"DISPÕE\s+SOBRE|DISPOR\s+SOBRE|ESTABELECER|ESTABELECE|"
            r"ALTERAR|ALTERA|CRIAR|CRIA|DEFINIR|DEFINE|"
            r"FIXAR|FIXA|DETERMINAR|DETERMINA)\b",
            re.IGNORECASE,
        )

        secondary_actions = re.compile(
            r"^(?:REVOGAR|REVOGA)\b",
            re.IGNORECASE,
        )

        article_pattern = re.compile(
            r"(?im)^\s*ART(?:IGO)?\.?\s*\d+\s*[º°o]?\s*[-–—.:]?\s*"
        )

        articles = list(article_pattern.finditer(tail))
        candidates = []

        # Primeiro examina os artigos que seguem RESOLVE.
        for article_index, article in enumerate(articles):
            end = (
                articles[article_index + 1].start()
                if article_index + 1 < len(articles)
                else len(tail)
            )

            body = tail[article.end():end]

            # Considera somente o primeiro parágrafo do artigo.
            body = re.split(r"\n\s*\n", body, maxsplit=1)[0]
            body = compact_spaces(body)

            if not body:
                continue

            # Não confundir relações de pessoas com o objeto do ato.
            if re.match(
                r"^(?:TITULAR|SUPLENTE)\s*:",
                body,
                re.IGNORECASE,
            ):
                continue

            if preferred_actions.match(body):
                candidates.append((0, body))
            elif secondary_actions.match(body):
                candidates.append((1, body))

        # Prioriza o objeto principal (DESIGNAR, INSTITUIR etc.)
        # em relação a disposições acessórias (REVOGAR).
        if candidates:
            candidates.sort(key=lambda item: item[0])
            result = candidates[0][1]

            # Limite máximo de 300 caracteres, sem cortar palavra.
            if len(result) > 300:
                result = result[:300].rsplit(" ", 1)[0]

            result = _clean_ementa(result)
            if result:
                return result

        # Fallback independente para documentos sem artigos identificáveis.
        for paragraph in re.split(r"\n\s*\n", tail):
            paragraph = compact_spaces(paragraph.strip())

            if (
                not paragraph
                or _is_structural_heading(paragraph)
                or re.match(
                    r"^(?:TITULAR|SUPLENTE)\s*:",
                    paragraph,
                    re.IGNORECASE,
                )
            ):
                continue

            result = _clean_ementa(paragraph)

            if result:
                if len(result) > 300:
                    result = result[:300].rsplit(" ", 1)[0]
                return result



def get_drive_files(folder_id: str) -> list[dict[str, Any]]:
    """Lista PDFs diretamente em uma pasta pública, sem usar a Google Drive API.

    O gdown lê a página pública da pasta. A listagem é feita em modo
    skip_download para obter IDs e nomes sem baixar os arquivos nessa etapa.
    Subpastas são ignoradas para preservar o comportamento anterior do projeto.
    """
    folder_url = DRIVE_FOLDER_URL.format(folder_id=folder_id)

    try:
        entries = gdown.download_folder(
            url=folder_url,
            skip_download=True,
            quiet=True,
        )
    except Exception as exc:
        raise CatalogError(
            "Não foi possível listar a pasta pública do Google Drive. "
            "Verifique se o compartilhamento permite acesso de leitor por link "
            f"e se o Google não está solicitando autenticação. Detalhes: {exc}"
        ) from exc

    files: list[dict[str, Any]] = []
    for entry in entries or []:
        relative_path = str(entry.path).replace("\\", "/")
        path = Path(relative_path)

        # O projeto lista somente arquivos diretamente na pasta informada.
        if len(path.parts) != 1:
            continue
        if path.suffix.lower() != ".pdf":
            continue

        files.append({
            "id": entry.id,
            "name": path.name,
            "webViewLink": f"https://drive.google.com/file/d/{entry.id}/view",
            "modifiedTime": "",
        })

    files.sort(key=lambda item: item["name"].casefold())
    return files


def download_pdf(file_id: str, destination: Path) -> None:
    """Baixa um PDF público pelo ID, sem API Key."""
    try:
        downloaded = gdown.download(
            id=file_id,
            output=str(destination),
            quiet=True,
        )
    except Exception as exc:
        raise CatalogError(f"Falha ao baixar o arquivo público do Drive: {exc}") from exc

    if not downloaded or not destination.is_file():
        raise CatalogError("O Google Drive não retornou o arquivo solicitado.")

    # Evita tentar abrir como PDF uma página HTML de erro/permissão do Drive.
    with destination.open("rb") as source:
        signature = source.read(5)
    if signature != b"%PDF-":
        destination.unlink(missing_ok=True)
        raise CatalogError(
            "O conteúdo baixado não parece ser um PDF. "
            "Verifique as permissões públicas do arquivo."
        )


def process_pdf(item: dict[str, Any]) -> dict[str, Any]:
    """Baixa e extrai título/ementa da primeira página."""
    file_id = item["id"]
    result: dict[str, Any] = {
        "file_id": file_id,
        "filename": item.get("name", "Documento sem nome"),
        "title": None,
        "ementa": None,
        "url": item.get("webViewLink") or f"https://drive.google.com/file/d/{file_id}/view",
        "modified": item.get("modifiedTime", ""),
        "status": "ok",
        "error": None,
    }

    with tempfile.TemporaryDirectory(prefix="pdf-catalog-") as temp_dir:
        pdf_path = Path(temp_dir) / "document.pdf"
        download_pdf(file_id, pdf_path)

        try:
            with fitz.open(pdf_path) as document:
                if document.page_count == 0:
                    raise CatalogError("PDF sem páginas.")
                page = document[0]
                # Capture page geometry while the document is still open.
                # PyMuPDF invalidates Page objects when the parent document closes.
                page_width = page.rect.width
                raw_text = page.get_text("text", sort=True)
                text = normalize_text(raw_text)
                blocks = []
                for block in page.get_text("blocks", sort=True):
                    if len(block) >= 5 and isinstance(block[4], str) and block[4].strip():
                        blocks.append((block[0], block[1], block[2], block[3], block[4].strip()))
        except (fitz.FileDataError, fitz.FileNotFoundError, RuntimeError) as exc:
            raise CatalogError(f"Não foi possível ler o PDF: {exc}") from exc

    if not text:
        result["status"] = "pendente"
        result["error"] = "Não foi encontrado texto na primeira página (PDF possivelmente digitalizado)."
        return result

    result["title"] = extract_resolution(text)
    result["ementa"] = extract_ementa(text, blocks, page_width)

    missing = []
    if not result["title"]:
        missing.append("identificação da resolução/portaria/instrução normativa")
    if not result["ementa"]:
        missing.append("ementa no cabeçalho ou após RESOLVE")

    if missing:
        result["status"] = "pendente"
        result["error"] = "Não foi possível identificar: " + " e ".join(missing) + "."

    return result


def build_catalog(
    records: list[dict[str, Any]],
    output: Path,
    title: str,
    template_name: str = "index",
) -> None:
    template_dir = Path(__file__).resolve().parent / "templates"
    env = Environment(
        loader=FileSystemLoader(str(template_dir)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template(f"{template_name}.html")

    def sort_key(item):
        title = item.get("title") or ""

        # Extrai o ano da identificação do ato normativo.
        years = re.findall(r"\b(?:19|20)\d{2}\b", title)

        year = int(years[-1]) if years else 0

        return (
            year == 0,  # Documentos sem ano ficam no final.
            -year,      # Ano mais recente primeiro.
            title.casefold(),
        )

    records.sort(key=sort_key)
    generated_at = datetime.now().astimezone().strftime("%d/%m/%Y às %H:%M")

    output.parent.mkdir(parents=True, exist_ok=True)
    rendered = template.render(
        title=title,
        documents=records,
        generated_at=generated_at,
        total=len(records),
        successful=sum(1 for item in records if item["status"] == "ok"),
        pending=sum(1 for item in records if item["status"] != "ok"),
    )

    # Escrita atômica: evita deixar um HTML parcialmente gravado.
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(rendered, encoding="utf-8")
    temporary.replace(output)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gera um catálogo HTML de PDFs de uma pasta pública do Google Drive."
    )
    parser.add_argument("--folder-id", required=True, help="ID da pasta pública do Google Drive.")
    parser.add_argument(
        "--output",
        default="output/index.html",
        help="Caminho do HTML gerado (padrão: output/index.html).",
    )
    parser.add_argument(
        "--title",
        default="Catálogo de Resoluções",
        help="Título exibido no catálogo.",
    )
    parser.add_argument(
        "--template",
        choices=("index", "catalogo"),
        default="index",
        help="Template HTML a utilizar: index (padrão) ou catalogo (layout compacto em lista).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    try:
        items = get_drive_files(args.folder_id)
        LOG.info("%d PDF(s) encontrado(s).", len(items))
        records = []

        for index, item in enumerate(items, start=1):
            LOG.info("[%d/%d] Processando %s", index, len(items), item.get("name", item["id"]))
            try:
                record = process_pdf(item)
            except CatalogError as exc:
                record = {
                    "file_id": item["id"],
                    "filename": item.get("name", "Documento sem nome"),
                    "title": None,
                    "ementa": None,
                    "url": item.get("webViewLink")
                    or f"https://drive.google.com/file/d/{item['id']}/view",
                    "modified": item.get("modifiedTime", ""),
                    "status": "pendente",
                    "error": str(exc),
                }
                LOG.warning("Não foi possível processar %s: %s", record["filename"], exc)
            records.append(record)

        build_catalog(records, Path(args.output), args.title, args.template)
        LOG.info(
            "Catálogo gerado: %s (%d documentos; %d pendências).",
            args.output,
            len(records),
            sum(1 for item in records if item["status"] != "ok"),
        )
        return 0

    except CatalogError as exc:
        LOG.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
