# PDF Catalog

Aplicação Python que lista PDFs de uma pasta pública do Google Drive, extrai da **primeira página** a identificação de resoluções, portarias e instruções normativas, além da respectiva ementa, e gera um catálogo HTML. A listagem e o download são feitos com `gdown`, sem Google Cloud API Key.

## Requisitos

- Python 3.10 ou superior.
- Pasta do Google Drive compartilhada como **Qualquer pessoa com o link – Leitor**.
- Acesso público aos PDFs individuais.

> O projeto não utiliza mais `GOOGLE_API_KEY`, credenciais do Google Cloud ou a Google Drive API v3. O `gdown` lê a página pública da pasta. Como esse mecanismo depende da estrutura do Google Drive, alterações feitas pelo Google podem exigir atualização da biblioteca ou do código.

## 1. Instalar

```bash
cd pdf-catalog

python3 -m venv .venv
source .venv/bin/activate

python -m pip install --upgrade pip
pip install -r requirements.txt
```

No Windows, ative o ambiente com:

```powershell
.venv\Scripts\Activate.ps1
```

## 2. Executar

```bash
python pdf_catalog.py \
  --folder-id "ID_DA_PASTA" \
  --output output/index.html \
  --title "Catálogo de Resoluções" \
  --template catalogo
```

O ID da pasta é o trecho da URL do Google Drive:

```text
https://drive.google.com/drive/folders/ID_DA_PASTA
```

Não é necessário configurar `GOOGLE_API_KEY` nem passar `--api-key`.

## 3. Templates

Os templates são independentes e ficam em `templates/`:

- `index.html`: layout original em cartões.
- `catalogo.html`: layout compacto inspirado no modelo de catálogo.

Selecione com `--template index` ou `--template catalogo`. O padrão é `index`.

## 4. Publicar

O arquivo `output/index.html` é independente do Python e pode ser publicado em qualquer servidor HTTP, por exemplo Nginx ou Apache.

Para testar localmente:

```bash
python -m http.server 8000 --directory output
```

Acesse http://localhost:8000

## Parâmetros

| Parâmetro | Obrigatório | Descrição |
|---|---:|---|
| `--folder-id` | Sim | ID da pasta pública do Drive |
| `--output` | Não | Caminho do HTML (padrão `output/index.html`) |
| `--title` | Não | Título da página |
| `--template` | Não | `index` (padrão) ou `catalogo` |

## Como funciona

1. `gdown.download_folder(..., skip_download=True)` lê a listagem da pasta pública e obtém IDs e nomes sem baixar os PDFs nessa etapa.
2. São selecionados arquivos PDF diretamente na pasta informada. Subpastas são ignoradas, preservando o comportamento anterior.
3. Cada PDF é baixado temporariamente com `gdown.download(id=...)`.
4. PyMuPDF extrai o texto e os blocos da primeira página.
5. As funções `extract_resolution()` e `extract_ementa()` identificam os metadados.
6. O Jinja2 gera o catálogo HTML usando o template selecionado.

Documentos sem texto extraível (por exemplo, PDFs digitalizados) ou sem os padrões esperados aparecem no catálogo como pendências. Esta versão não executa OCR.

## Limitações e observações

- A pasta e os PDFs precisam permitir acesso público de leitura. Se o Google exigir login, confirmação ou autorização, o `gdown` não conseguirá acessá-los anonimamente.
- A listagem por `gdown` não é uma API oficial de listagem do Drive; depende da página pública e pode ser afetada por mudanças no Google.
- O script não percorre subpastas.
- A extração é baseada em padrões textuais e pode precisar de ajustes conforme a diagramação real dos PDFs.
- O link de visualização respeita as permissões do próprio documento.

## Ajustar os padrões

A função `extract_resolution()` reconhece cabeçalhos `RESOLUÇÃO`, `PORTARIA` e `INSTRUÇÃO NORMATIVA` (também aceita `INSTRUCAO NORMATIVA`, sem acento). A função `extract_ementa()` localiza a ementa após a identificação completa do ato normativo ou, independentemente (OR), após `RESOLVE`. Se os documentos tiverem uma redação ou diagramação diferente, ajuste essas funções.
