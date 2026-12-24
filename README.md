🇧🇷 Português · [🇺🇸 English](README.en.md)

# Pomar Ampulheta

Cópias de segurança automáticas da pasta pessoal num disco externo, com histórico por hora, dia e semana.

Faz parte do **[Pomar OS](https://github.com/Pomar-OS/pomar-os)**, que dá o jeito do Mac a qualquer computador com Ubuntu 24.04, principalmente aos Macs antigos. O desenvolvimento acontece no `pomar-os`; este repositório é uma cópia sincronizada a cada versão, para quem quer estudar ou reaproveitar só este programa.

![Ampulheta](https://raw.githubusercontent.com/Pomar-OS/pomar-os/main/docs/imagens/ampulheta.webp)

## O que faz

- Backup com rsync e links físicos: cada cópia parece completa, mas só ocupa o que mudou
- Retenção como no Mac: por hora nas últimas 24 h, por dia no último mês, por semana depois
- Disco cheio: apaga a cópia mais antiga; cada cópia só vale depois de terminar
- Restauração com linha do tempo; nada roda até você escolher o disco
- Nunca lista as partições do sistema nem a do macOS

## Usar

O jeito mais simples é instalar o Pomar OS inteiro: veja o [guia de instalação](https://github.com/Pomar-OS/pomar-os/blob/main/docs/INSTALAR.md).

Para estudar ou rodar só este programa num Ubuntu 24.04 com KDE Plasma 5, o código está em `src/` (com `src/comum/`, a biblioteca comum dos apps). As dependências de cada app estão na etapa `75-macos.sh` do pomar-os.

Os nomes que aparecem na tela vêm do pacote de marca (`src/comum/marca.py`).

## Testes

Os arquivos `teste_*.py` rodam sem tela (`QT_QPA_PLATFORM=offscreen`), com dados e serviços falsos.

## Licença e autores

GPL-3.0. Criado por **Alan Grossi** e **Claude** (Anthropic), 2026.

