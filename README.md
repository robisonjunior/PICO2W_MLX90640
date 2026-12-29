# Câmera Térmica com Raspberry Pi Pico 2 W, MLX90640-BAB e Display ST7796S

Aplicação de imagem térmica embarcada desenvolvida em **MicroPython** para o **Raspberry Pi Pico 2 W (RP2350)** montado na placa **EP-0172**, utilizando o sensor infravermelho **MLX90640-BAB** ($32 \times 24$ pixels), display LCD **ST7796S** ($480 \times 320$ físico / $240 \times 160$ lógico) e painel capacitivo **GT911**.

O sistema foi otimizado para operar sem erros de alocação de memória (`MemoryError`), com resiliência contra ruído no barramento $\text{I}^2\text{C}$ (`[Errno 5] EIO`), aceleração via **Viper** e paleta de cores calibrada no padrão visual do fabricante (**azul-escuro $\rightarrow$ azul-vivo $\rightarrow$ roxo/violeta $\rightarrow$ magenta $\rightarrow$ vermelho-vivo**).

https://pt.aliexpress.com/item/1005013304853226.html?spm=a2g0o.order_list.order_list_main.5.3b21caa4kTx059&gatewayAdapt=glo2bra

https://pt.aliexpress.com/item/1005004740731799.html?spm=a2g0o.order_list.order_list_main.64.4335caa43FFdl8&gatewayAdapt=glo2bra

---

## 1. Funcionalidades Principais

* **Leitura Térmica Estável:** Aquisição alternada de subpáginas (`SP:0` e `SP:1`) do sensor MLX90640-BAB via $\text{I}^2\text{C}1$ a $400\text{ kHz}$ com lógica automática de *retry*.
* **Otimização de Memória:** Buffers pré-alocados (`array.array`, `bytearray` e `memoryview`) com coleta de lixo (`gc.collect()`) periódica, evitando fragmentação do heap no RP2350.
* **Suavização e Interpolação em Tempo Real:**
  * Filtro temporal **EMA** ($\alpha = 0.35$) para reduzir cintilação entre subpáginas.
  * Filtro espacial **Gaussiano $3 \times 3$** (kernel ponderado $\frac{1}{16}$) para eliminar degraus.
  * Interpolação bilinear de $32 \times 24$ para $120 \times 64$ (ocupando $240 \times 128$ pixels lógicos em células $2 \times 2$).
* **Renderização Acelerada (Viper):** Preenchimento direto do *framebuffer* RGB565 com *byte-swap* unificado e envio ao ST7796S com rotação de $180^\circ$ e duplicação $2\times$.
* **Interface Tátil (GT911):**
  * Botão **`MODO`**: alterna entre as escalas **`ABS`** (dinâmica), **`REC`** (recorte de silhueta) e **`FIX`** ($18.5\text{ }^\circ\text{C}$ a $34.0\text{ }^\circ\text{C}$).
  * Botão **`ZERAR FND`**: recalibra a linha de base (*bias*) das subpáginas `SP:0` e `SP:1`.
  * Feedback sonoro via *buzzer* PWM ao tocar na tela.
* **Telemetria na Tela e Serial:** Exibição contínua de `MAX`, `CTR`, `MIN`, modo ativo e subpágina (`SP`), além de log a cada $2\text{ s}$ no REPL/Thonny.

---

## 2. Hardware e Pinagem

| Periférico | Interface | Pino RP2350 (Pico 2 W) | Observações |
| :--- | :--- | :--- | :--- |
| **MLX90640-BAB** (`0x33`) | $\text{I}^2\text{C}1$ (`400 kHz`) | `GP14` (SDA), `GP15` (SCL) | Alimentação $3.3\text{ V}$ (faixa $2.9\text{ V} \dots 3.6\text{ V}$), FOV $55^\circ \times 35^\circ$ |
| **Display ST7796S** | $\text{SPI}0$ (`60 MHz`) | `GP2` (SCK), `GP3` (MOSI), `GP4` (MISO) | `GP5` (CS), `GP6` (DC), `GP7` (RST) |
| **Touch GT911** (`0x5D`/`0x14`) | $\text{I}^2\text{C}0$ (`400 kHz`) | `GP8` (SDA), `GP9` (SCL) | `GP10` (TPRST), `GP11` (TPINT) |
| **Buzzer** | PWM | `GP13` | Feedback de toque |
| **LED RGB** | GPIO | `GP12` | Mantido em nível baixo (`0`) na EP-0172 |
| **LEDs Auxiliares** | GPIO | `GP16` (`D1`), `GP17` (`D2`) | `D1` alterna a cada quadro renderizado |

---

## 3. Arquitetura e Fluxograma de Funcionamento

O diagrama abaixo representa o fluxo de inicialização, aquisição, filtragem, mapeamento de cores e renderização do `main.py` em conjunto com o driver `mlx90640.py`.

```mermaid
flowchart TD
    A[Início: Boot RP2350 @ 200 MHz] --> B[Configura GPIOs, LEDs e Buzzer PWM]
    B --> C[Inicializa Display ST7796S via SPI0 @ 60 MHz]
    C --> D[Reset e Scan do Touch GT911 via I2C0]
    D --> E[Inicializa MLX90640-BAB via I2C1 @ 400 kHz]
    E --> F[Lê EEPROM, aloca buffers fixos e ajusta taxa para 4 Hz]
    F --> G[Gera LUT de cores 256 níveis e executa gc.collect]
    G --> H{Loop Principal}

    H --> I[Lê Touch GT911 com debounce 150 ms]
    I --> J{Botão pressionado?}
    J -- MODO --> K[Alterna ABS / REC / FIX]
    J -- ZERAR FND --> L[Zera bias das subpáginas + bip]
    J -- Nenhum --> M[Aguarda novo quadro MLX90640]
    K --> M
    L --> M

    M --> N{Status bit 0x0008?}
    N -- Timeout --> H
    N -- OK (SP:0 ou SP:1) --> O[Lê RAM 832 palavras com retry I2C]
    O --> P[Calcula frame relativo da subpágina ativa]
    P --> Q[Aplica filtro temporal EMA alpha = 0.35]
    Q --> R[Aplica filtro espacial Gaussiano 3x3]
    R --> S[Calcula MIN, CTR, MAX e limites t_min / t_max]
    S --> T[Interpolação bilinear 32x24 -> 120x64 + quantização LUT]
    T --> U[preencher_blocos_viper direto no framebuffer RGB565]
    U --> V[Desenha mira central, barra superior e botões]
    V --> W[enviar_tela via Viper rot180 + duplicação 2x no SPI0]
    W --> X{Erro I2C / Exceção?}
    X -- Sim --> Y[Exibe ERRO MLX90640 + contador e executa gc.collect]
    Y --> H
    X -- Não --> Z[Alterna LED D1, log serial 2 s e gc.collect periódico]
    Z --> H
```

---

## 4. Estrutura de Arquivos

Salve todos os arquivos abaixo na raiz do **Raspberry Pi Pico 2 W** (por exemplo, usando o Thonny):

```text
/
├── main.py         # Aplicação principal, UI, interpolação e renderização Viper
├── mlx90640.py     # Driver otimizado do MLX90640-BAB com retry I2C e buffers fixos
├── st7796.py       # Driver do controlador de display ST7796S (SPI0)
└── README.md       # Documentação do projeto
```

---

## 5. Detalhes de Processamento de Imagem e Cores

### 5.1. Paleta de Cores (Estilo do Fabricante)
Para manter fidelidade à referência visual do fabricante e evitar o aspecto de mosaico (*byte-swap* inconsistente), tanto a **LUT de 256 níveis** quanto os elementos da **interface gráfica** utilizam a mesma função `rgb565_swapped(r, g, b)`.

| Posição Normalizada | Cor RGB aproximada | Representação Térmica |
| :---: | :---: | :--- |
| `0.00` | `(0, 0, 120)` | Azul escuro (fundo frio) |
| `0.22` | `(0, 35, 255)` | Azul puro vibrante |
| `0.45` | `(115, 0, 235)` | Roxo / violeta (contorno) |
| `0.68` | `(225, 0, 155)` | Magenta / pink (ombros e braços) |
| `0.88` | `(255, 0, 55)` | Vermelho-rosa quente |
| `1.00` | `(255, 15, 0)` | Vermelho vivo (rosto / picos) |

### 5.2. Resolução e Desempenho
* **Entrada nativa:** $32 \times 24$ pixels ($768$ sensores FIR).
* **Saída interpolada:** $120 \times 64$ índices (`bytearray` de $7.680$ bytes).
* **Área no framebuffer lógico:** células $2 \times 2$ pixels $\rightarrow$ $240 \times 128$ pixels úteis (entre a barra superior de $14\text{ px}$ e a barra inferior de $18\text{ px}$).
* **Saída física no LCD:** $480 \times 320$ pixels (rotação de $180^\circ$ e duplicação $2\times$ por coluna via `@micropython.viper`).

---

## 6. Como Executar e Calibrar

1. Copie `st7796.py`, `mlx90640.py` e `main.py` para a raiz do **Raspberry Pi Pico 2 W**.
2. Execute `main.py` pelo Thonny (ou reinicie a placa para execução automática).
3. **Calibração rápida do fundo:** Aponte o sensor para uma superfície uniforme (parede ou mesa), sem objetos quentes no campo de visão, e toque em **`ZERAR FND`**.
4. **Orientação horizontal:** Se a imagem aparecer espelhada em relação ao movimento da sua mão, altere `ESPELHAR_X = False` para `ESPELHAR_X = True` no `main.py`.
5. **Ajuste de emissividade:** O padrão está em `0.95` (compatível com a referência do fabricante e pele humana). Para superfícies reflexivas ou metálicas, ajuste o parâmetro `emissivity` na instância de `MLX90640`.

---

## 7. Solução de Problemas Comuns

| Sintoma / Mensagem | Causa Provável | Solução |
| :--- | :--- | :--- |
| `MemoryError: memory allocation failed` | Fragmentação do heap por alocações dentro do loop | Certifique-se de usar as versões de `mlx90640.py` e `main.py` com buffers pré-alocados e `gc.collect()`. |
| `AttributeError: 'MLX90640' object has no attribute '_raw'` | Ordem incorreta de inicialização em `__init__` | Mantenha `self._raw = bytearray(128)` antes da chamada `self._ler_eeprom()`. |
| `[Errno 5] EIO` no LCD | Ruído no barramento $\text{I}^2\text{C}1$, cabos longos ou clock alto | Mantenha `freq=400_000` (ou reduza para `200_000`), `definir_taxa_hz(4)` e revise os jumpers `GP14`/`GP15`/`3V3`/`GND`. |
| Cores em mosaico (verde/roxo embaralhado) | Divergência de *byte-swap* entre a LUT e a UI | Use sempre `rgb565_swapped()` tanto na construção de `PALETA` quanto nas cores fixas da interface. |
| Imagem muito escura ou toda vermelha | Faixa `t_min`/`t_max` fora da amplitude real da cena | Toque em **`MODO`** para alternar entre `ABS`, `REC` e `FIX`, e pressione **`ZERAR FND`**. |

---

## 8. Referências

* Melexis **MLX90640** $32 \times 24$ IR Array Short Form Datasheet (Revisão 3 — TO39, FOV $55^\circ \times 35^\circ$ para `ESF-BAB`).
* Documentação oficial do MicroPython para RP2350 (Raspberry Pi Pico 2 W).
