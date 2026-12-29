from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

PASTA = Path(__file__).resolve().parent
SAIDA = PASTA / "type3_sem_tounicode.pdf"

LINHAS = [
    "CLAUSULA QUINTA - DO REAJUSTE. Os precos serao reajustados anualmente pelo IPCA.",
    "CLAUSULA SEXTA - DA VIGENCIA. Este contrato vigorara ate 10/12/2026.",
    "CLAUSULA NONA - DA CONFIDENCIALIDADE. As partes manterao sigilo sobre as informacoes.",
]


def _codificar(linha: str) -> str:
    return "".join("\\%03o" % (ord(ch) - 31) for ch in linha)


def montar_postscript() -> str:
    nomes = " ".join(f"/g{c}" for c in range(1, 96))
    ps = f"""%!PS
10 dict begin
/FontType 3 def
/FontMatrix [0.001 0 0 0.001 0 0] def
/FontBBox [0 -250 1000 900] def
/Encoding 256 array def
0 1 255 {{ Encoding exch /.notdef put }} for
Encoding 1 [{nomes}] putinterval
/BuildChar {{
  exch begin
  600 0 0 -250 600 900 setcachedevice
  /Helvetica findfont 1000 scalefont setfont
  0 0 moveto
  ( ) dup 0 4 -1 roll 31 add put show
  end
}} def
currentdict
end
/FonteSemUnicode exch definefont pop
/FonteSemUnicode findfont 11 scalefont setfont
"""
    y = 700
    for linha in LINHAS:
        ps += f"72 {y} moveto ({_codificar(linha)}) show\n"
        y -= 20
    return ps + "showpage\n"


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        ps = Path(tmp) / "type3.ps"
        ps.write_text(montar_postscript(), encoding="ascii")
        subprocess.run(
            ["gs", "-q", "-dNOPAUSE", "-dBATCH", "-sDEVICE=pdfwrite", f"-sOutputFile={SAIDA}", str(ps)],
            check=True,
        )
    print(f"Gerado: {SAIDA}")


if __name__ == "__main__":
    main()
