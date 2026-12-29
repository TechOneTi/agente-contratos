from __future__ import annotations

from html.parser import HTMLParser

TAGS_IGNORADAS = frozenset({"script", "style", "head", "title", "noscript", "template"})
TAGS_BLOCO = frozenset({"p", "div", "table", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6"})
TAGS_QUEBRA_ANTES = frozenset({"br", "li", "tr"})
TAGS_CELULA = frozenset({"td", "th"})
SEPARADOR_CELULA = " | "


class _Extrator(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.partes: list[str] = []
        self._ignoradas: list[str] = []
        self._celula_na_linha = False

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in TAGS_IGNORADAS:
            self._ignoradas.append(tag)
            return
        if self._ignoradas:
            return
        if tag == "tr":
            self._celula_na_linha = False
        if tag in TAGS_CELULA:
            if self._celula_na_linha:
                self.partes.append(SEPARADOR_CELULA)
            self._celula_na_linha = True
        elif tag in TAGS_BLOCO or tag in TAGS_QUEBRA_ANTES:
            self.partes.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in TAGS_IGNORADAS:
            if tag in self._ignoradas:
                while self._ignoradas and self._ignoradas.pop() != tag:
                    pass
            return
        if not self._ignoradas and tag in TAGS_BLOCO:
            self.partes.append("\n")

    def handle_data(self, dados: str) -> None:
        if not self._ignoradas:
            self.partes.append(dados)


def html_para_texto(html: str) -> str:
    extrator = _Extrator()
    extrator.feed(html)
    extrator.close()
    linhas = [" ".join(linha.split()) for linha in "".join(extrator.partes).split("\n")]
    saida: list[str] = []
    for linha in linhas:
        if linha:
            saida.append(linha)
        elif saida and saida[-1] != "":
            saida.append("")
    return "\n".join(saida).strip()
