"""
Klient pomiarowy symulatora analizatora widma (PyVISA + SCPI).

Uruchomienie (przy działającym serwerze simulator.scpi_server):
    python clients/python_pyvisa/pyvisa_client.py
    python clients/python_pyvisa/pyvisa_client.py --backend @py
"""

from __future__ import annotations

import argparse
import matplotlib.pyplot as plt
import pyvisa


SCPI_INF_THRESHOLD = 9.9e37


def parse_csv_floats(raw: str) -> list[float]:
    """Zamienia odpowiedź CSV (np. '0.0,12.2,24.4') na listę liczb float."""
    return [float(item) for item in raw.split(",") if item.strip()]


def format_scpi_metric(value: float, unit: str, decimals: int = 2) -> str:
    """Formatuje wynik, rozpoznając umowną nieskończoność SCPI (±9.91E+37)."""
    if value >= SCPI_INF_THRESHOLD:
        return f"+inf {unit}"
    if value <= -SCPI_INF_THRESHOLD:
        return f"-inf {unit}"
    return f"{value:.{decimals}f} {unit}"


def check_errors(inst: pyvisa.resources.MessageBasedResource) -> list[str]:
    """Odczytuje całą kolejkę błędów przyrządu (SYST:ERR?) aż do '0,\"No error\"'."""
    errors: list[str] = []
    for _ in range(50):
        resp = inst.query("SYST:ERR?").strip()
        if resp.startswith("0,") or resp.startswith("+0,"):
            break
        errors.append(resp)
    return errors


def run_measurement(
    resource_name: str,
    backend: str | None = None,
    show_plot: bool = True,
) -> None:
    # Gdy backend=None, PyVISA automatycznie wybierze dostępny sterownik (NI-VISA lub pyvisa-py)
    rm = pyvisa.ResourceManager(backend) if backend else pyvisa.ResourceManager()
    print(f"Aktywny backend VISA: {rm.visalib}")
    print(f"Łączenie z zasobem:   {resource_name}")

    try:
        with rm.open_resource(resource_name) as inst:
            # Jawne ustawienie znaku końca linii i timeoutu (w ms)
            inst.read_termination = "\n"
            inst.write_termination = "\n"
            inst.timeout = 5000

            # 1. Identyfikacja i reset przyrządu
            idn = inst.query("*IDN?").strip()
            print(f"Połączono z:          {idn}")
            inst.write("*RST")

            # 2. Konfiguracja generatora sygnału testowego
            inst.write("SOUR:FREQ 1234.5")           # Częstotliwość f0 [Hz]
            inst.write("SOUR:AMPL 1.0")              # Amplituda szczytowa [V_peak]
            inst.write("SOUR:OFFS 0.0")              # Składowa stała DC [V]
            inst.write("SOUR:HARM 2:0.1,3:0.05")     # Harmoniczne: rząd:amplituda_Vpeak
            inst.write("SOUR:NOIS 0.005")            # Szum biały [V_rms]
            inst.write("SOUR:SEED 42")               # Stałe ziarno (powtarzalne testy)

            # 3. Konfiguracja analizatora widma
            inst.write("SENS:ACQ:SRAT 100000")       # Częstotliwość próbkowania [Hz]
            inst.write("SENS:SWE:POIN 8192")         # Długość bufora próbek
            inst.write("SENS:WIND BLAC")             # Okno czasowe
            inst.write("SENS:FREQ:STAR 0")           # Początek zakresu [Hz]
            inst.write("SENS:FREQ:STOP 10000")       # Koniec zakresu [Hz]

            # 4. Wyzwolenie pomiaru i synchronizacja (*OPC? czeka na zakończenie)
            inst.write("INIT:IMM")
            opc = inst.query("*OPC?").strip()
            if opc != "1":
                print(f"[!] Nieoczekiwana odpowiedź na *OPC?: {opc}")

            # 5. Odczyt parametrów wynikowych (z bufora ostatniego pomiaru)
            f0_hz = float(inst.query("CALC:MARK:FREQ?"))
            vrms = float(inst.query("CALC:MARK:VRMS?"))
            thd_pct = float(inst.query("CALC:MARK:THD?"))
            thd_db = float(inst.query("CALC:MARK:THD:DB?"))
            snr_db = float(inst.query("CALC:MARK:SNR?"))
            sinad_db = float(inst.query("CALC:MARK:SINA?"))

            # 6. Odczyt śladu widma (oś X i Y jako ciągi CSV)
            n_points = int(inst.query("TRAC:POIN?"))
            freqs = parse_csv_floats(inst.query("TRAC:FREQ?"))
            mags_dbv = parse_csv_floats(inst.query("TRAC:DATA?"))

            # 7. Sprawdzenie kolejki błędów SCPI
            errors = check_errors(inst)
    finally:
        rm.close()

    print("\n=== WYNIKI POMIARU (PyVISA + SCPI) ===")
    print(f"Liczba punktów widma: {n_points} (odebrano {len(mags_dbv)})")
    print(f"f0 (wykryta):         {format_scpi_metric(f0_hz, 'Hz', 2)}")
    print(f"Vrms (podstawowa):    {format_scpi_metric(vrms, 'V', 4)}")
    print(f"THD [%]:              {format_scpi_metric(thd_pct, '%', 3)}")
    print(f"THD [dB]:             {format_scpi_metric(thd_db, 'dB', 2)}")
    print(f"SNR [dB]:             {format_scpi_metric(snr_db, 'dB', 2)}")
    print(f"SINAD [dB]:           {format_scpi_metric(sinad_db, 'dB', 2)}")

    if errors:
        print("\n[!] Wykryto błędy w kolejce SCPI:")
        for err in errors:
            print(f"    {err}")
    else:
        print('\nKolejka błędów SCPI:  0,"No error"')

    if show_plot:
        plt.figure(figsize=(10, 5))
        plt.plot(freqs, mags_dbv, linewidth=1.2)
        plt.title(
            f"Analizator widma (PyVISA/SCPI) | f0={f0_hz:.1f} Hz | "
            f"THD={thd_pct:.2f}% | SNR={snr_db:.2f} dB"
        )
        plt.xlabel("Częstotliwość [Hz]")
        plt.ylabel("Amplituda [dBV]")
        plt.grid(True, linestyle="--", alpha=0.6)
        plt.ylim(-120, 10)
        plt.tight_layout()
        plt.show()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Klient pomiarowy symulatora analizatora widma (PyVISA + SCPI)."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Adres IP serwera SCPI")
    parser.add_argument("--port", type=int, default=5025, help="Port TCP serwera SCPI")
    parser.add_argument(
        "--backend",
        default=None,
        help="Backend PyVISA: np. '@py' (pyvisa-py) lub puste dla domyślnego (NI-VISA)",
    )
    parser.add_argument(
        "--no-plot",
        action="store_true",
        help="Nie wyświetlaj wykresu matplotlib",
    )
    args = parser.parse_args()

    resource = f"TCPIP0::{args.host}::{args.port}::SOCKET"
    run_measurement(resource_name=resource, backend=args.backend, show_plot=not args.no_plot)


if __name__ == "__main__":
    main()