from __future__ import annotations

import argparse
from collections import deque
import math
import socket
import threading

from simulator.dsp_engine import SpectrumAnalyzerDSP


IDN_STRING = "KSP-PW,SpecAnSim,0001,1.0.0"
SCPI_POS_INF = "9.91E+37"
SCPI_NEG_INF = "-9.91E+37"

# Mapowanie aliasów nazw SCPI
_SEGMENT_ALIASES: dict[str, str] = {
    "SOURCE": "SOUR",
    "FREQUENCY": "FREQ",
    "AMPLITUDE": "AMPL",
    "OFFSET": "OFFS",
    "NOISE": "NOIS",
    "HARMONIC": "HARM",
    "HARMONICS": "HARM",
    "SENSE": "SENS",
    "START": "STAR",
    "CENTER": "CENT",
    "SWEEP": "SWE",
    "POINTS": "POIN",
    "ACQUIRE": "ACQ",
    "SRATE": "SRAT",
    "WINDOW": "WIND",
    "VRANGE": "VRAN",
    "INITIATE": "INIT",
    "IMMEDIATE": "IMM",
    "TRACE": "TRAC",
    "CALCULATE": "CALC",
    "MARKER": "MARK",
    "SYSTEM": "SYST",
    "ERROR": "ERR",
    "COUNT": "COUN",
    "SINAD": "SINA",
}

class ScpiError(Exception):
    """Wyjątek reprezentujący błąd trafiający do kolejki SYST:ERR?."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ScpiSpectrumServer:
    """
    Lekki serwer TCP/IP obsługujący komendy SCPI zakończone znakiem nowej linii ('\\n').
    Kompatybilny z zasobem VISA typu: TCPIP0::<host>::<port>::SOCKET.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 5025,
        verbose: bool = True,
    ) -> None:
        self.host = host
        self.port = port
        self.verbose = verbose

        self.dsp = SpectrumAnalyzerDSP()
        self._lock = threading.Lock()
        self._error_queue: deque[str] = deque(maxlen=50)
        self._running = False

    # Obsługa sieciowa

    def serve_forever(self) -> None:
        """Uruchamia pętlę akceptowania połączeń TCP."""
        self._running = True
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server_sock:
            server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server_sock.bind((self.host, self.port))
            server_sock.listen(5)
            server_sock.settimeout(0.5)  # CTRL+C w pętli akceptowania połączeń

            print("=" * 64)
            print("  Symulator Analizatora Widma (Serwer SCPI over TCP/IP)")
            print(f"  Nasłuch:      {self.host}:{self.port}")
            print(f"  Zasób VISA:   TCPIP0::{self.host}::{self.port}::SOCKET")
            print(f"  IDN:          {IDN_STRING}")
            print("  Zakończenie:  Ctrl+C")
            print("=" * 64)

            try:
                while self._running:
                    try:
                        conn, addr = server_sock.accept()
                    except socket.timeout:
                        continue
                    thread = threading.Thread(
                        target=self._handle_client,
                        args=(conn, addr),
                        daemon=True,
                    )
                    thread.start()
            except KeyboardInterrupt:
                print("\n[!] Zamykanie serwera SCPI...")
            finally:
                self._running = False

    def _handle_client(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        peer = f"{addr[0]}:{addr[1]}"
        print(f"[+] Połączono z {peer}")
        conn.settimeout(0.5)
        buffer = b""

        try:
            while self._running:
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break

                if not chunk:
                    break

                buffer += chunk
                while b"\n" in buffer:
                    raw_line, buffer = buffer.split(b"\n", 1)
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue

                    response = self.process_line(line)
                    if response is not None:
                        try:
                            conn.sendall((response + "\n").encode("utf-8"))
                        except OSError:
                            return
        finally:
            conn.close()
            print(f"[-] Rozłączono {peer}")

    # --- Parser i obsługa linii SCPI ---

    def process_line(self, line: str) -> str | None:
        """
        Przetwarza jedną linię SCPI (może zawierać wiele komend oddzielonych ';').
        Zwraca odpowiedź tekstową (dla zapytań) lub None (dla samych zapisów).
        """
        if self.verbose:
            print(f"[RX] {line}")

        responses: list[str] = []
        commands = [part.strip() for part in line.split(";") if part.strip()]

        with self._lock:
            for cmd in commands:
                try:
                    reply = self._execute_command(cmd)
                    if reply is not None:
                        responses.append(reply)
                except ScpiError as err:
                    self._push_error(err.code, err.message)
                    if self.verbose:
                        print(f"[ERR] {err.code},\"{err.message}\"")
                except ValueError as err:
                    self._push_error(-222, f"Data out of range; {err}")
                    if self.verbose:
                        print(f"[ERR] -222,\"Data out of range; {err}\"")
                except Exception as err:
                    self._push_error(-310, f"System error; {err}")
                    if self.verbose:
                        print(f"[ERR] -310,\"System error; {err}\"")

        if not responses:
            return None

        full_reply = ";".join(responses)
        if self.verbose:
            self._log_tx(full_reply)
        return full_reply

    def _execute_command(self, raw_cmd: str) -> str | None:
        parts = raw_cmd.split(None, 1)
        raw_header = parts[0]
        arg = parts[1].strip() if len(parts) > 1 else ""

        is_query = raw_header.endswith("?")
        if is_query:
            raw_header = raw_header[:-1]

        header = self._normalize_header(raw_header)
        if header == "INIT":
            header = "INIT:IMM"

        # IEEE 488.2
        if header == "*IDN":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return IDN_STRING

        if header == "*RST":
            self._require_setter(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            self.dsp.reset()
            self._error_queue.clear()
            return None

        if header == "*CLS":
            self._require_setter(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            self._error_queue.clear()
            return None

        if header == "*OPC":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return "1"

        # SYSTEM
        if header == "SYST:ERR":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            if not self._error_queue:
                return '0,"No error"'
            return self._error_queue.popleft()

        if header == "SYST:ERR:COUN":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return str(len(self._error_queue))

        # SOURCE (generator testowy)
        if header == "SOUR:FREQ":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return f"{self.dsp.fund_freq:.6f}"
            freq = self._parse_float(self._require_arg(arg, raw_cmd), "SOUR:FREQ")
            nyquist = self.dsp.sample_rate / 2.0
            if freq <= 0.0 or freq >= nyquist:
                raise ScpiError(
                    -222,
                    f"Data out of range; f0 musi być w przedziale (0, {nyquist:.1f}) Hz.",
                )
            self.dsp.fund_freq = freq
            return None

        if header == "SOUR:AMPL":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return f"{self.dsp.fund_amp:.6f}"
            amp = self._parse_float(self._require_arg(arg, raw_cmd), "SOUR:AMPL")
            if amp < 0.0:
                raise ScpiError(-222, "Data out of range; amplituda nie może być ujemna.")
            self.dsp.fund_amp = amp
            return None

        if header == "SOUR:OFFS":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return f"{self.dsp.dc_offset:.6f}"
            self.dsp.dc_offset = self._parse_float(self._require_arg(arg, raw_cmd), "SOUR:OFFS")
            return None

        if header == "SOUR:NOIS":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return f"{self.dsp.noise_rms:.6g}"
            noise = self._parse_float(self._require_arg(arg, raw_cmd), "SOUR:NOIS")
            if noise < 0.0:
                raise ScpiError(-222, "Data out of range; poziom szumu nie może być ujemny.")
            self.dsp.noise_rms = noise
            return None

        if header == "SOUR:HARM":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                if not self.dsp.harmonics:
                    return "NONE"
                return ",".join(
                    f"{order}:{amp:g}" for order, amp in sorted(self.dsp.harmonics.items())
                )
            val = self._require_arg(arg, raw_cmd)
            if val.upper() in {"NONE", "OFF", "CLEAR"}:
                self.dsp.set_harmonics({})
                return None
            parsed: dict[int, float] = {}
            for item in val.split(","):
                item = item.strip()
                if not item:
                    continue
                pair = item.split(":")
                if len(pair) != 2:
                    raise ScpiError(
                        -104,
                        f"Data type error; oczekiwano 'rząd:amplituda' (otrzymano '{item}').",
                    )
                order = self._parse_int(pair[0].strip(), "rząd harmonicznej")
                amp = self._parse_float(pair[1].strip(), "amplituda harmonicznej")
                parsed[order] = amp
            self.dsp.set_harmonics(parsed)
            return None

        if header == "SOUR:SEED":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return "NONE" if self.dsp.seed is None else str(self.dsp.seed)
            val = self._require_arg(arg, raw_cmd)
            if val.upper() in {"NONE", "OFF"}:
                self.dsp.seed = None
            else:
                seed = self._parse_int(val, "SOUR:SEED")
                if seed < 0:
                    raise ScpiError(-222, "Data out of range; ziarno RNG musi być >= 0.")
                self.dsp.seed = seed
            return None

        # SENSE (konfiguracja analizatora)
        if header == "SENS:ACQ:SRAT":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return f"{self.dsp.sample_rate:.2f}"
            srat = self._parse_float(self._require_arg(arg, raw_cmd), "SENS:ACQ:SRAT")
            if srat <= 0.0:
                raise ScpiError(-222, "Data out of range; częstotliwość próbkowania musi być > 0.")
            self.dsp.sample_rate = srat
            nyquist = srat / 2.0
            if self.dsp.stop_freq > nyquist:
                self.dsp.stop_freq = nyquist
            if self.dsp.start_freq >= self.dsp.stop_freq:
                self.dsp.start_freq = 0.0
            return None

        if header == "SENS:SWE:POIN":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return str(self.dsp.num_samples)
            points = self._parse_int(self._require_arg(arg, raw_cmd), "SENS:SWE:POIN")
            if points < 64:
                raise ScpiError(-222, "Data out of range; liczba próbek musi wynosić >= 64.")
            self.dsp.num_samples = points
            return None

        if header == "SENS:WIND":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return self.dsp.window_type
            self.dsp.set_window(self._require_arg(arg, raw_cmd))
            return None

        if header == "SENS:FREQ:STAR":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return f"{self.dsp.start_freq:.3f}"
            start = self._parse_float(self._require_arg(arg, raw_cmd), "SENS:FREQ:STAR")
            self.dsp.set_freq_span(start, self.dsp.stop_freq)
            return None

        if header == "SENS:FREQ:STOP":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return f"{self.dsp.stop_freq:.3f}"
            stop = self._parse_float(self._require_arg(arg, raw_cmd), "SENS:FREQ:STOP")
            self.dsp.set_freq_span(self.dsp.start_freq, stop)
            return None

        if header == "SENS:FREQ:CENT":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                center = 0.5 * (self.dsp.start_freq + self.dsp.stop_freq)
                return f"{center:.3f}"
            center = self._parse_float(self._require_arg(arg, raw_cmd), "SENS:FREQ:CENT")
            nyquist = self.dsp.sample_rate / 2.0
            cur_span = self.dsp.stop_freq - self.dsp.start_freq
            new_start = max(0.0, center - 0.5 * cur_span)
            new_stop = min(nyquist, center + 0.5 * cur_span)
            self.dsp.set_freq_span(new_start, new_stop)
            return None

        if header == "SENS:FREQ:SPAN":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return f"{self.dsp.stop_freq - self.dsp.start_freq:.3f}"
            span = self._parse_float(self._require_arg(arg, raw_cmd), "SENS:FREQ:SPAN")
            if span <= 0.0:
                raise ScpiError(-222, "Data out of range; szerokość pasma SPAN musi być > 0.")
            nyquist = self.dsp.sample_rate / 2.0
            center = 0.5 * (self.dsp.start_freq + self.dsp.stop_freq)
            new_start = max(0.0, center - 0.5 * span)
            new_stop = min(nyquist, center + 0.5 * span)
            self.dsp.set_freq_span(new_start, new_stop)
            return None

        if header == "SENS:HARM:MAX":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return str(self.dsp.max_harmonics)
            max_h = self._parse_int(self._require_arg(arg, raw_cmd), "SENS:HARM:MAX")
            if max_h < 2:
                raise ScpiError(-222, "Data out of range; maksymalny rząd harmonicznej >= 2.")
            self.dsp.max_harmonics = max_h
            return None

        if header == "SENS:ADC:BITS":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return "OFF" if self.dsp.adc_bits is None else str(self.dsp.adc_bits)
            val = self._require_arg(arg, raw_cmd)
            if val.upper() in {"OFF", "NONE"}:
                self.dsp.adc_bits = None
            else:
                bits = self._parse_int(val, "SENS:ADC:BITS")
                if not (4 <= bits <= 24):
                    raise ScpiError(-222, "Data out of range; rozdzielczość ADC musi być w [4, 24].")
                self.dsp.adc_bits = bits
            return None

        if header == "SENS:ADC:VRAN":
            if is_query:
                self._require_no_arg(arg, raw_cmd)
                return f"{self.dsp.adc_vrange:.4f}"
            vrange = self._parse_float(self._require_arg(arg, raw_cmd), "SENS:ADC:VRAN")
            if vrange <= 0.0:
                raise ScpiError(-222, "Data out of range; zakres ADC musi być > 0.")
            self.dsp.adc_vrange = vrange
            return None

        # INITIATE (wyzwolenie pomiaru)
        if header == "INIT:IMM":
            self._require_setter(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            self.dsp.measure()
            return None

        # TRACE (dane widma)
        if header == "TRAC:POIN":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return str(len(self.dsp.last_result.mag_dbv_span))

        if header == "TRAC:FREQ":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return ",".join(f"{v:.3f}" for v in self.dsp.last_result.freqs_span)

        if header == "TRAC:DATA":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return ",".join(f"{v:.4f}" for v in self.dsp.last_result.mag_dbv_span)

        # CALCULATE (parametry wynikowe)
        if header == "CALC:MARK:FREQ":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return self._format_float(self.dsp.last_result.fundamental_freq_hz, 4)

        if header == "CALC:MARK:VRMS":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return self._format_float(self.dsp.last_result.fundamental_vrms, 6)

        if header == "CALC:MARK:THD":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return self._format_float(self.dsp.last_result.thd_percent, 6)

        if header == "CALC:MARK:THD:DB":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return self._format_float(self.dsp.last_result.thd_db, 6)

        if header == "CALC:MARK:SNR":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return self._format_float(self.dsp.last_result.snr_db, 6)

        if header == "CALC:MARK:SINA":
            self._require_query(is_query, raw_cmd)
            self._require_no_arg(arg, raw_cmd)
            return self._format_float(self.dsp.last_result.sinad_db, 6)

        raise ScpiError(-113, f"Undefined header; {raw_header}")

    # Pomocnicze

    @staticmethod
    def _normalize_header(raw_header: str) -> str:
        cleaned = raw_header.strip().lstrip(":").upper()
        segments = cleaned.split(":")
        return ":".join(_SEGMENT_ALIASES.get(seg, seg) for seg in segments)

    @staticmethod
    def _require_query(is_query: bool, raw_cmd: str) -> None:
        if not is_query:
            raise ScpiError(-113, f"Undefined header; '{raw_cmd}' wymaga znaku '?'")

    @staticmethod
    def _require_setter(is_query: bool, raw_cmd: str) -> None:
        if is_query:
            raise ScpiError(-113, f"Undefined header; '{raw_cmd}' nie jest zapytaniem")

    @staticmethod
    def _require_arg(arg: str, raw_cmd: str) -> str:
        if not arg:
            raise ScpiError(-109, f"Missing parameter; {raw_cmd}")
        return arg

    @staticmethod
    def _require_no_arg(arg: str, raw_cmd: str) -> None:
        if arg:
            raise ScpiError(-108, f"Parameter not allowed; {raw_cmd}")

    @staticmethod
    def _parse_float(arg: str, name: str) -> float:
        try:
            val = float(arg)
        except ValueError as exc:
            raise ScpiError(-104, f"Data type error; {name} musi być liczbą.") from exc
        if not math.isfinite(val):
            raise ScpiError(-222, f"Data out of range; {name} musi być liczbą skończoną.")
        return val

    @staticmethod
    def _parse_int(arg: str, name: str) -> int:
        try:
            val = float(arg)
        except ValueError as exc:
            raise ScpiError(-104, f"Data type error; {name} musi być liczbą całkowitą.") from exc
        if not math.isfinite(val) or not val.is_integer():
            raise ScpiError(-104, f"Data type error; {name} musi być liczbą całkowitą.")
        return int(val)

    @staticmethod
    def _format_float(value: float, decimals: int = 6) -> str:
        if math.isnan(value):
            return SCPI_POS_INF
        if math.isinf(value):
            return SCPI_POS_INF if value > 0 else SCPI_NEG_INF
        return f"{value:.{decimals}f}"

    def _push_error(self, code: int, message: str) -> None:
        self._error_queue.append(f'{code},"{message}"')

    @staticmethod
    def _log_tx(payload: str) -> None:
        if len(payload) > 100:
            items = payload.count(",") + 1
            size_kb = len(payload.encode("utf-8")) / 1024.0
            print(f"[TX] {payload[:60]}... ({items} elem., {size_kb:.1f} kB)")
        else:
            print(f"[TX] {payload}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Symulator analizatora widma udostępniający interfejs SCPI przez TCP/IP."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Adres IP nasłuchu (domyślnie 127.0.0.1)")
    parser.add_argument("--port", type=int, default=5025, help="Port TCP (domyślnie 5025)")
    parser.add_argument("--quiet", action="store_true", help="Wyłącz logowanie pojedynczych komend [RX]/[TX]")
    args = parser.parse_args()

    server = ScpiSpectrumServer(host=args.host, port=args.port, verbose=not args.quiet)
    server.serve_forever()


if __name__ == "__main__":
    main()