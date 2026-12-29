from machine import Pin, SPI, I2C, PWM, freq
from st7796 import ST7796
from mlx90640 import MLX90640
import framebuf
import micropython
import uctypes
import array
import gc
import time

# ============================================================================
# 1. Clock do RP2350 e periféricos da placa EP-0172
# ============================================================================
# Eleva o RP2350 (Raspberry Pi Pico 2 W) para 200 MHz para absorver a
# interpolação bilinear, o filtro espacial e o envio SPI sem engasgos.
freq(200_000_000)

# Garante estado conhecido nos pinos de indicação da EP-0172:
# GP12 é o LED RGB (mantido apagado para não vazar luz/ruído na bancada);
# GP16 e GP17 são LEDs auxiliares de status.
Pin(12, Pin.OUT, value=0)
led_d1 = Pin(16, Pin.OUT, value=0)
led_d2 = Pin(17, Pin.OUT, value=0)

# Buzzer em PWM no GP13, iniciado em duty 0 (silêncio no boot).
buzzer = PWM(Pin(13))
buzzer.duty_u16(0)


def bip(f=1900, ms=18):
    """Emite um pulso curto no buzzer para feedback tátil/sonoro de toque."""
    buzzer.freq(f)
    buzzer.duty_u16(14000)
    time.sleep_ms(ms)
    buzzer.duty_u16(0)


# ============================================================================
# 2. Display ST7796S (SPI0) e Touch Capacitivo GT911 (I2C0)
# ============================================================================
# Barramento SPI0 a 60 MHz para o painel ST7796S (480x320 físicos).
spi = SPI(
    0,
    baudrate=60_000_000,
    polarity=0,
    phase=0,
    sck=Pin(2),
    mosi=Pin(3),
    miso=Pin(4),
)
tft = ST7796(spi, cs=Pin(5), dc=Pin(6), rst=Pin(7))

# Sequência de reset do GT911 (TPRST=GP10, TPINT=GP11) para estabilizar
# o endereço I2C antes do scan no I2C0 (GP8/GP9).
tp_rst = Pin(10, Pin.OUT, value=0)
tp_int = Pin(11, Pin.OUT, value=0)
time.sleep_ms(50)
tp_rst(1)
time.sleep_ms(10)
tp_int.init(Pin.IN)
time.sleep_ms(100)

i2c0 = I2C(0, sda=Pin(8), scl=Pin(9), freq=400_000)
devs0 = i2c0.scan()
GT911_ADDR = 0x5D if 0x5D in devs0 else (0x14 if 0x14 in devs0 else None)

# ============================================================================
# 3. Sensor Térmico MLX90640-BAB (I2C1 @ 400 kHz, endereço 0x33)
# ============================================================================
# 400 kHz reduz [Errno 5] EIO em cabos jumper; 4 Hz mantém leitura estável
# entre as subpáginas SP:0 e SP:1. Emissividade 0.98 favorece pele/roupa.
i2c1 = I2C(1, sda=Pin(14), scl=Pin(15), freq=400_000)
cam = MLX90640(i2c1, addr=0x33, emissivity=0.98)
cam.definir_taxa_hz(4)
gc.collect()

# ============================================================================
# 4. Framebuffer lógico (240x160 RGB565) -> físico (480x320) e paleta Ironbow
# ============================================================================
W, H = 240, 160
buf = bytearray(W * H * 2)                          # 76,8 KB pré-alocados
fb = framebuf.FrameBuffer(buf, W, H, framebuf.RGB565)
linha_320 = bytearray(320 * 2)                      # Buffer de linha para envio SPI
gc.collect()


def rgb565_swapped(r, g, b):
    """
    Converte RGB888 para RGB565 com troca de bytes (byte-swap).
    Manter o mesmo endianness na LUT e na UI evita o mosaico/glitch de cores.
    """
    r = 255 if r > 255 else (0 if r < 0 else r)
    g = 255 if g > 255 else (0 if g < 0 else g)
    b = 255 if b > 255 else (0 if b < 0 else b)
    c = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
    return ((c & 0xFF) << 8) | (c >> 8)


def _lerp(a, b, t):
    """Interpolação linear simples entre dois escalares."""
    return a + (b - a) * t


# Âncoras clássicas de câmera térmica (Ironbow): evitam verde puro no meio
# para manter transição natural do fundo frio até os picos de pele/mão.
_ANCHORS = (
    (0.00,   4,   0,  24),  # Quase preto/índigo (mais frio)
    (0.18,  28,   8, 110),  # Azul índigo (fundo)
    (0.38, 128,  14, 130),  # Roxo/violeta
    (0.58, 215,  32,  48),  # Vermelho-magenta
    (0.76, 255, 118,   0),  # Laranja (rosto/mão)
    (0.90, 255, 215,  35),  # Amarelo quente
    (1.00, 255, 252, 235),  # Branco quente (pico)
)

# Tabela de consulta (LUT) de 256 níveis pré-calculada no boot.
LUT_LEN = 256
PALETA = array.array("H", [0] * LUT_LEN)
for i in range(LUT_LEN):
    pos = i / (LUT_LEN - 1)
    idx = 0
    while idx < len(_ANCHORS) - 2 and pos > _ANCHORS[idx + 1][0]:
        idx += 1
    p0, r0, g0, b0 = _ANCHORS[idx]
    p1, r1, g1, b1 = _ANCHORS[idx + 1]
    t = (pos - p0) / (p1 - p0) if p1 > p0 else 0.0
    PALETA[i] = rgb565_swapped(
        int(_lerp(r0, r1, t)),
        int(_lerp(g0, g1, t)),
        int(_lerp(b0, b1, t)),
    )

# Cores fixas da UI usando o mesmo rgb565_swapped da LUT.
C_BG      = rgb565_swapped(10, 15, 25)
C_BARRA   = rgb565_swapped(18, 26, 42)
C_AZUL    = rgb565_swapped(35, 135, 255)
C_CIANO   = rgb565_swapped(60, 230, 255)
C_VERDE   = rgb565_swapped(45, 225, 115)
C_AMARELO = rgb565_swapped(255, 215, 45)
C_VERM    = rgb565_swapped(220, 45, 55)
C_BRANCO  = rgb565_swapped(245, 248, 252)

# Ponteiros fixos passados às rotinas Viper (zero alocação no loop).
PTR_FB    = uctypes.addressof(buf)
PTR_LINHA = uctypes.addressof(linha_320)
PTR_PAL   = uctypes.addressof(PALETA)


@micropython.viper
def extrair_coluna_rot180_2x(src_addr: int, dst_addr: int, col_x: int):
    """
    Lê uma coluna do framebuffer 240x160 rotacionada 180° e duplica cada
    pixel na vertical (160 -> 320) dentro de `linha_320`.
    """
    src: ptr16 = ptr16(src_addr)
    dst: ptr16 = ptr16(dst_addr)
    d_idx: int = 0
    y: int = 159
    while y >= 0:
        px: int = src[y * 240 + col_x]
        dst[d_idx] = px
        dst[d_idx + 1] = px
        d_idx += 2
        y -= 1


@micropython.viper
def preencher_blocos_viper(
    fb_addr: int,
    idx_addr: int,
    pal_addr: int,
    nx: int,
    ny: int,
    cw: int,
    ch: int,
    oy: int,
):
    """
    Pinta diretamente no `buf` RGB565 os blocos (cw x ch) correspondentes à
    grade interpolada (nx x ny), evitando milhares de chamadas `fb.fill_rect`.
    """
    fb_p: ptr16 = ptr16(fb_addr)
    idx_p: ptr8 = ptr8(idx_addr)
    pal_p: ptr16 = ptr16(pal_addr)
    ry: int = 0
    while ry < ny:
        py: int = oy + ry * ch
        row_base: int = ry * nx
        rx: int = 0
        while rx < nx:
            color: int = pal_p[idx_p[row_base + rx]]
            px: int = rx * cw
            dy: int = 0
            while dy < ch:
                dst_row: int = (py + dy) * 240 + px
                dx: int = 0
                while dx < cw:
                    fb_p[dst_row + dx] = color
                    dx += 1
                dy += 1
            rx += 1
        ry += 1


def enviar_tela():
    """Envia o quadro completo (480x320 físicos) ao ST7796S duplicando colunas."""
    tft.set_window(0, 0, 319, 479)
    tft.dc(1)
    tft.cs(0)
    write = spi.write
    for x in range(240):
        extrair_coluna_rot180_2x(PTR_FB, PTR_LINHA, x)
        write(linha_320)
        write(linha_320)
    tft.cs(1)


# ============================================================================
# 5. Leitura do toque (GT911) e helpers de interface
# ============================================================================
ultimo_toque_ms = 0
toque_ativo_ant = False


def ler_toque_240x160():
    """Lê o GT911, mapeia para 240x160 e aplica debounce de 150 ms."""
    global toque_ativo_ant, ultimo_toque_ms
    if not GT911_ADDR:
        return None
    st = i2c0.readfrom_mem(GT911_ADDR, 0x814E, 1, addrsize=16)[0]
    if st & 0x80:
        n = st & 0x0F
        pt = None
        if n > 0:
            d = i2c0.readfrom_mem(GT911_ADDR, 0x8150, 4, addrsize=16)
            raw_x = d[0] | (d[1] << 8)
            raw_y = d[2] | (d[3] << 8)
            tx = max(0, min(239, raw_y >> 1))
            ty = 159 - max(0, min(159, raw_x >> 1))
            pt = (tx, ty)
        # Limpa o registrador de status do GT911 para liberar próximo evento.
        i2c0.writeto_mem(GT911_ADDR, 0x814E, b"\x00", addrsize=16)

        agora = time.ticks_ms()
        if pt and not toque_ativo_ant and time.ticks_diff(agora, ultimo_toque_ms) > 150:
            ultimo_toque_ms = agora
            toque_ativo_ant = True
            bip(2000, 14)
            return pt
        if not pt:
            toque_ativo_ant = False
    return None


def em_caixa(pt, x, y, w, h):
    """Retorna True se o toque (tx, ty) cair dentro do retângulo (x, y, w, h)."""
    if not pt:
        return False
    return (x <= pt[0] <= x + w) and (y <= pt[1] <= y + h)


def botao_fino(x, y, w, h, rotulo, cor_fundo, cor_texto=C_BRANCO):
    """Desenha um botão com contorno branco e texto centralizado."""
    fb.fill_rect(x, y, w, h, cor_fundo)
    fb.rect(x, y, w, h, C_BRANCO)
    tx = x + max(2, (w - len(rotulo) * 8) // 2)
    ty = y + max(1, (h - 8) // 2)
    fb.text(rotulo, tx, ty, cor_texto)


# ============================================================================
# 6. Suavização espacial e interpolação bilinear (32x24 -> 80x64)
# ============================================================================
# Grade 80x64 com células de 3x2 px ocupa 240x128 (entre as barras de 14 e 18 px).
NX, NY = 80, 64
CW, CH = 3, 2
OY = 14
img_idx = bytearray(NX * NY)
PTR_IDX = uctypes.addressof(img_idx)

# Buffers pré-alocados para EMA temporal e suavização Gaussiana 3x3.
frame_suave = array.array("f", [25.0] * 768)
frame_filt = array.array("f", [25.0] * 768)
ALPHA_EMA = 0.35


def suavizar_32x24_gauss(src, dst):
    """Aplica kernel Gaussiano 3x3 (peso 1/16) para reduzir degraus entre subpáginas."""
    for r in range(24):
        r0 = r - 1 if r > 0 else 0
        r2 = r + 1 if r < 23 else 23
        row = r * 32
        row0 = r0 * 32
        row2 = r2 * 32
        for c in range(32):
            c0 = c - 1 if c > 0 else 0
            c2 = c + 1 if c < 31 else 31
            s = (
                src[row0 + c0] + 2.0 * src[row0 + c] + src[row0 + c2]
                + 2.0 * src[row + c0] + 4.0 * src[row + c] + 2.0 * src[row + c2]
                + src[row2 + c0] + 2.0 * src[row2 + c] + src[row2 + c2]
            ) * (1.0 / 16.0)
            dst[row + c] = s


def interpolar_indices(frame, out_idx, nx, ny, t_min, inv_rng):
    """
    Faz interpolação bilinear da matriz 32x24 para (nx x ny) e já quantiza
    cada valor para o índice da `PALETA` (0..LUT_LEN-1).
    """
    esc_x = 31.0 / (nx - 1)
    esc_y = 23.0 / (ny - 1)
    max_i = LUT_LEN - 1
    for ry in range(ny):
        gy = ry * esc_y
        y0 = int(gy)
        y1 = y0 + 1 if y0 < 23 else 23
        fy = gy - y0
        row0 = y0 * 32
        row1 = y1 * 32
        base_out = ry * nx
        for rx in range(nx):
            gx = rx * esc_x
            x0 = int(gx)
            x1 = x0 + 1 if x0 < 31 else 31
            fx = gx - x0

            v00 = frame[row0 + x0]
            v10 = frame[row0 + x1]
            v01 = frame[row1 + x0]
            v11 = frame[row1 + x1]

            top = v00 + (v10 - v00) * fx
            bot = v01 + (v11 - v01) * fx
            val = top + (bot - top) * fy

            idx = int((val - t_min) * inv_rng)
            if idx < 0:
                idx = 0
            elif idx > max_i:
                idx = max_i
            out_idx[base_out + rx] = idx


# ============================================================================
# 7. Loop principal de captura, escala térmica e exibição
# ============================================================================
modo_escala = 0  # 0 = ABS (dinâmico), 1 = REC (recorte), 2 = FIX (21..37 °C)
NOMES_MODO = ("ABS", "REC", "FIX")
t_log = 0
iter_gc = 0
t_min_filt = 21.0
t_max_filt = 36.0
erros_consecutivos = 0

while True:
    agora = time.ticks_ms()
    pt = ler_toque_240x160()

    # Alterna modo de escala térmica (ABS / REC / FIX).
    if pt and em_caixa(pt, 2, 142, 66, 17):
        modo_escala = (modo_escala + 1) % 3
    # Recalibra a linha de base das subpáginas no driver MLX90640.
    elif pt and em_caixa(pt, 72, 142, 92, 17):
        cam.zerar_fundo()
        bip(2400, 30)

    try:
        sp = cam.aguardar_frame(timeout_ms=500)
        if sp is not None:
            ta, vdd = cam.calcular_frame(sp)
            erros_consecutivos = 0
            f = cam.frame

            # Filtro temporal EMA + varredura de MIN/MAX sem alocar listas.
            t_min_val = f[0]
            t_max_val = f[0]
            for i in range(768):
                val = ALPHA_EMA * f[i] + (1.0 - ALPHA_EMA) * frame_suave[i]
                frame_suave[i] = val
                if val < t_min_val:
                    t_min_val = val
                if val > t_max_val:
                    t_max_val = val

            suavizar_32x24_gauss(frame_suave, frame_filt)
            t_ctr_val = frame_filt[384]

            # Amortece os extremos para reduzir cintilação entre SP:0 e SP:1.
            t_min_filt = 0.80 * t_min_filt + 0.20 * t_min_val
            t_max_filt = 0.80 * t_max_filt + 0.20 * t_max_val

            if modo_escala == 0:
                t_min = t_min_filt
                t_max = max(t_min + 9.0, t_max_filt)
            elif modo_escala == 1:
                t_min = t_min_filt + 2.0
                t_max = max(t_min + 9.0, t_max_filt)
            else:
                t_min = 21.0
                t_max = 37.0

            inv_rng = (LUT_LEN - 1) / (t_max - t_min)
            interpolar_indices(frame_filt, img_idx, NX, NY, t_min, inv_rng)
            preencher_blocos_viper(PTR_FB, PTR_IDX, PTR_PAL, NX, NY, CW, CH, OY)

            # Mira central de referência.
            fb.hline(115, 78, 11, C_BRANCO)
            fb.vline(120, 73, 11, C_BRANCO)

            # Barra superior de telemetria.
            fb.fill_rect(0, 0, 240, 14, C_BARRA)
            fb.text("MAX:{:.1f}".format(t_max_val), 2, 3, C_VERM)
            fb.text("CTR:{:.1f}".format(t_ctr_val), 74, 3, C_CIANO)
            fb.text("MIN:{:.1f}".format(t_min_val), 146, 3, C_AMARELO)
            fb.text(NOMES_MODO[modo_escala], 214, 3, C_VERDE)

            # Barra inferior de controles táteis.
            fb.fill_rect(0, 142, 240, 18, C_BARRA)
            botao_fino(2, 143, 66, 16, "MODO", C_AZUL)
            botao_fino(72, 143, 92, 16, "ZERAR FND", C_VERDE, C_BG)
            fb.text("SP:{}".format(sp), 174, 147, C_BRANCO)

            enviar_tela()
            led_d1.value(not led_d1.value())

            # Log periódico no Shell do Thonny a cada 2 s.
            if time.ticks_diff(agora, t_log) >= 2000:
                t_log = agora
                print(
                    "{} | SP:{} | Ta:{:.1f} | MIN:{:.1f} | CTR:{:.1f} | MAX:{:.1f}".format(
                        NOMES_MODO[modo_escala], sp, ta, t_min_val, t_ctr_val, t_max_val
                    )
                )

        # Coleta de lixo periódica para manter o heap estável.
        iter_gc += 1
        if iter_gc >= 30:
            iter_gc = 0
            gc.collect()

    except Exception as e:
        # Exibe falhas transitórias (ex.: EIO no I2C1) sem travar o loop.
        erros_consecutivos += 1
        gc.collect()
        fb.fill(C_BG)
        fb.fill_rect(0, 0, 240, 14, C_BARRA)
        fb.text("ERRO MLX90640", 6, 3, C_VERM)
        fb.text(str(e)[:28], 6, 40, C_AMARELO)
        fb.text("TENT:{}".format(erros_consecutivos), 6, 60, C_CIANO)
        botao_fino(2, 143, 66, 16, "MODO", C_AZUL)
        enviar_tela()
        time.sleep_ms(120)