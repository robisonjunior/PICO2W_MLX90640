import array
import time


def _i16(v):
    """Converte um inteiro sem sinal de 16 bits em complemento de dois (signed int16)."""
    return v - 0x10000 if (v & 0x8000) else v


class MLX90640:
    """
    Driver enxuto para o MLX90640-BAB em MicroPython (RP2350 / Pico 2 W).

    Características principais:
    - Pré-aloca todos os buffers no __init__ para evitar fragmentação de heap / MemoryError.
    - Usa leitura I2C com retry para absorver falhas transitórias ([Errno 5] EIO).
    - Mantém compensação relativa por subpágina (SP:0 e SP:1) para estabilizar
      o contraste térmico de mão/rosto na bancada.
    """

    def __init__(self, i2c, addr=0x33, emissivity=0.98):
        self.i2c = i2c
        self.addr = addr
        self.emissivity = emissivity

        # Buffers fixos alocados antes de qualquer leitura I2C (evita AttributeError e GC excessivo)
        self._raw = bytearray(128)               # Buffer temporário para blocos de até 64 palavras u16
        self._st = bytearray(2)                  # Buffer de status do registrador 0x8000
        self._ctrl_arr = array.array("H", [0])   # Buffer para leitura/escrita de controle
        self.ram = array.array("H", [0] * 832)   # Cópia da RAM interna do sensor (0x0400)
        self._vals = array.array("f", [0.0] * 768)   # Valores brutos convertidos da subpágina ativa
        self.frame = array.array("f", [25.0] * 768)  # Matriz 32x24 em °C acumulada entre SP:0 e SP:1
        self._bias_sp = [None, None]             # Linha de base por subpágina (0 e 1)
        self.ganho_rel = 0.14                    # Ganho relativo (°C por unidade de delta)

        # Lê a EEPROM logo na inicialização para confirmar comunicação com o sensor
        self.ee = self._ler_eeprom()

    def _ler_mem_retry(self, reg_addr, mv, tentativas=4):
        """Lê um fatiamento (memoryview) da memória I2C com novas tentativas em caso de EIO."""
        for t in range(tentativas):
            try:
                self.i2c.readfrom_mem_into(self.addr, reg_addr, mv, addrsize=16)
                return
            except OSError:
                if t == tentativas - 1:
                    raise
                time.sleep_ms(3 + t * 2)

    def _ler_bloco_u16(self, base_addr, count, dst):
        """Lê `count` palavras de 16 bits (big-endian) a partir de `base_addr` para `dst`."""
        raw = self._raw
        mv_raw = memoryview(raw)

        for idx in range(0, count, 64):
            n = 64 if (count - idx) >= 64 else (count - idx)
            nbytes = n * 2
            addr = base_addr + idx
            pos = 0

            while pos < nbytes:
                chunk = 16 if (nbytes - pos) >= 16 else (nbytes - pos)
                # O endereço do MLX90640 avança em palavras (pos >> 1)
                self._ler_mem_retry(addr + (pos >> 1), mv_raw[pos:pos + chunk])
                pos += chunk

            for i in range(n):
                dst[idx + i] = (raw[i * 2] << 8) | raw[i * 2 + 1]

    def _ler_eeprom(self):
        """Lê as 832 palavras da EEPROM (0x2400..0x273F)."""
        ee = array.array("H", [0] * 832)
        self._ler_bloco_u16(0x2400, 832, ee)
        return ee

    def definir_taxa_hz(self, hz=4):
        """
        Configura a taxa de atualização do MLX90640 no registrador 0x800D.
        Em I2C a 400 kHz com jumpers, 4 Hz costuma ser o melhor equilíbrio entre fluidez e EIO.
        """
        mapa = {1: 0x01, 2: 0x02, 4: 0x03, 8: 0x04, 16: 0x05}
        code = mapa.get(hz, 0x03)

        self._ler_bloco_u16(0x800D, 1, self._ctrl_arr)
        ctrl = self._ctrl_arr[0]
        novo = (ctrl & ~0x0380) | (code << 7)

        self.i2c.writeto_mem(
            self.addr,
            0x800D,
            bytes([(novo >> 8) & 0xFF, novo & 0xFF]),
            addrsize=16,
        )
        time.sleep_ms(50)

    def zerar_fundo(self):
        """Força recalibração da linha de base das duas subpáginas no próximo ciclo."""
        self._bias_sp[0] = None
        self._bias_sp[1] = None

    def aguardar_frame(self, timeout_ms=800):
        """
        Aguarda o bit de novo dado (0x0008) em 0x8000, limpa o flag e copia a RAM.
        Retorna a subpágina ativa (0 ou 1) ou None em caso de timeout.
        """
        t0 = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), t0) < timeout_ms:
            self._ler_mem_retry(0x8000, memoryview(self._st))
            status = (self._st[0] << 8) | self._st[1]

            if status & 0x0008:
                subpage = status & 0x0007
                # Limpa o bit de novo quadro preservando a configuração
                self.i2c.writeto_mem(self.addr, 0x8000, b"\x00\x00", addrsize=16)
                self._ler_bloco_u16(0x0400, 832, self.ram)
                return subpage

            time.sleep_ms(5)
        return None

    def calcular_frame(self, subpage):
        """
        Atualiza apenas os pixels pertencentes à `subpage` (padrão xadrez 32x24)
        em `self.frame`, preservando a outra subpágina para evitar cintilação.
        Retorna `(ta, vdd)`.
        """
        ram = self.ram
        vals = self._vals

        # Estimativa estável de Ta a partir do PTAT bruto (800)
        ptat = _i16(ram[800])
        ta = 25.0 + (ptat - 19000) * 0.002 if ptat else 25.0
        if ta < 5.0 or ta > 50.0:
            ta = 25.0
        vdd = 3.30

        soma = 0.0
        cnt = 0
        for p in range(768):
            r = p // 32
            c = p % 32
            if ((r & 1) ^ (c & 1)) != subpage:
                continue
            v = float(_i16(ram[p]))
            vals[p] = v
            soma += v
            cnt += 1

        media_sp = (soma / cnt) if cnt else 0.0
        if self._bias_sp[subpage] is None:
            self._bias_sp[subpage] = media_sp

        bias = self._bias_sp[subpage]
        em_corr = 0.98 / self.emissivity if self.emissivity > 0.05 else 1.0
        ganho = self.ganho_rel * em_corr

        for p in range(768):
            r = p // 32
            c = p % 32
            if ((r & 1) ^ (c & 1)) != subpage:
                continue

            temp_c = ta + ((vals[p] - bias) * ganho)
            if temp_c < 10.0:
                temp_c = 10.0
            elif temp_c > 45.0:
                temp_c = 45.0
            self.frame[p] = temp_c

        return ta, vdd