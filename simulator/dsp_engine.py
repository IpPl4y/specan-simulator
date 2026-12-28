from __future__ import annotations

from dataclasses import dataclass, field
import numpy as np
from scipy.signal import get_window


# Mapowanie nazw okien:
# (nazwa w scipy.signal.get_window, szerokość połówkowa)
WINDOW_CONFIG: dict[str, tuple[str, int]] = {
    "RECT": ("boxcar", 1),
    "HANN": ("hann", 3),
    "HAMM": ("hamming", 3),
    "BLAC": ("blackmanharris", 4),
    "FLAT": ("flattop", 5),
}


@dataclass
class MeasurementResult:
    """Wynik pojedynczego pomiaru (akwizycji i analizy FFT)."""

    freqs_span: np.ndarray          # Oś częstotliwości (wybrany zakres) [start, stop]
    mag_dbv_span: np.ndarray        # Widmo amplitudowe w dBV
    freqs_full: np.ndarray          # Pełna oś częstotliwości [0, fs/2]
    mag_dbv_full: np.ndarray        # Pełne widmo w dBV
    time_axis: np.ndarray           # Oś czasu [s]
    waveform: np.ndarray            # Przebieg czasowy [V]

    fundamental_freq_hz: float      # Wykryta częstotliwość podstawowa [Hz]
    fundamental_vrms: float         # Wyznaczona wartość skuteczna składowej podstawowej [V]
    thd_percent: float              # Całkowite zniekształcenia harmoniczne [%]
    thd_db: float                   # THD w skali logarytmicznej [dB]
    snr_db: float                   # Stosunek sygnału do szumu [dB]
    sinad_db: float                 # Stosunek sygnału do szumu ze zniekształceniem [dB]
    harmonic_powers: dict[int, float] = field(default_factory=dict)


class SpectrumAnalyzerDSP:
    """
    Symulator toru akwizycji i analizy widmowej na wzór Digilent Analog Discovery 2.
    Odpowiada za generację sygnału testowego i analizę widmową.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Przywraca nastawy domyślne (patrz -> *RST)."""
        # Parametry akwizycji i analizy
        self.sample_rate: float = 100_000.0        # fs [Hz]
        self.num_samples: int = 8192               # N (rozmiar bufora jak w AD2)
        self.window_type: str = "BLAC"             # Domyślnie Blackman-Harris
        self.start_freq: float = 0.0               # Zakres wyświetlanego widma [Hz]
        self.stop_freq: float = 50_000.0           # Domyślnie Nyquist
        self.max_harmonics: int = 10               # Maksymalny rząd harmonicznych liczonych do THD

        # Opcjonalnie: symulacja przetwornika ADC (14 bitów, +-2.5 V lub +-25 V)
        self.adc_bits: int | None = None           # None = idealny float64
        self.adc_vrange: float = 2.5               # Zakres bipolarny +-adc_vrange [V]

        # Parametry wbudowanego generatora sygnału testowego
        self.fund_freq: float = 1_000.0            # f0 [Hz]
        self.fund_amp: float = 1.0                 # Amplituda szczytowa (V_peak) [V]
        self.dc_offset: float = 0.0                # Składowa stała [V]
        self.harmonics: dict[int, float] = {       # {rząd_harmonicznej: amplituda_V_peak}
            2: 0.05,
            3: 0.02,
        }
        self.noise_rms: float = 1e-3               # Wartość skuteczna białego szumu gaussowskiego [V_rms]
        self.seed: int | None = None               # Ziarno generatora liczb losowych

        self._last_result: MeasurementResult | None = None

    # Metody walidacji danych wejściowych)

    def set_window(self, window_name: str) -> None:
        key = window_name.strip().upper()
        if key not in WINDOW_CONFIG:
            valid = ", ".join(WINDOW_CONFIG.keys())
            raise ValueError(f"Nieznane okno '{window_name}'. Dostępne: {valid}")
        self.window_type = key

    def set_freq_span(self, start_hz: float, stop_hz: float) -> None:
        nyquist = self.sample_rate / 2.0
        if start_hz < 0.0 or stop_hz <= start_hz or stop_hz > nyquist:
            raise ValueError(
                f"Niepoprawny zakres [{start_hz}, {stop_hz}] Hz dla fs={self.sample_rate} Hz."
            )
        self.start_freq = float(start_hz)
        self.stop_freq = float(stop_hz)

    def set_harmonics(self, harmonics: dict[int, float]) -> None:
        cleaned: dict[int, float] = {}
        for order, amp in harmonics.items():
            if order < 2:
                raise ValueError(f"Rząd harmonicznej musi wynosić co najmniej 2 (otrzymano {order}).")
            if amp < 0.0:
                raise ValueError(f"Amplituda harmonicznej nie może być ujemna ({amp}).")
            if amp > 0.0:
                cleaned[int(order)] = float(amp)
        self.harmonics = cleaned

    # Generacja sygnału

    def generate_signal(self) -> tuple[np.ndarray, np.ndarray]:
        """Generuje wektor czasu oraz sygnał złożony z f0, harmonicznych, DC i szumu."""
        rng = np.random.default_rng(self.seed)
        t = np.arange(self.num_samples, dtype=np.float64) / self.sample_rate

        signal = np.full(self.num_samples, self.dc_offset, dtype=np.float64)
        signal += self.fund_amp * np.sin(2.0 * np.pi * self.fund_freq * t)

        for order, amp in self.harmonics.items():
            signal += amp * np.sin(2.0 * np.pi * (order * self.fund_freq) * t)

        if self.noise_rms > 0.0:
            signal += rng.normal(loc=0.0, scale=self.noise_rms, size=self.num_samples)

        if self.adc_bits is not None:
            signal = self._quantize_adc(signal)

        return t, signal

    def _quantize_adc(self, signal: np.ndarray) -> np.ndarray:
        """Symuluje kwantyzację i nasycenie przetwornika ADC."""
        assert self.adc_bits is not None
        levels = 2 ** self.adc_bits
        lsb = (2.0 * self.adc_vrange) / levels
        clipped = np.clip(signal, -self.adc_vrange, self.adc_vrange - lsb)
        return np.round(clipped / lsb) * lsb

    # Analiza widmowa

    def measure(self, external_signal: np.ndarray | None = None) -> MeasurementResult:
        """
        Wykonuje pełny cykl pomiarowy:
        generuje sygnał (lub przyjmuje zewnętrzny), liczy FFT oraz SNR/THD.
        """
        if external_signal is None:
            t, x = self.generate_signal()
        else:
            x = np.asarray(external_signal, dtype=np.float64)
            self.num_samples = len(x)
            t = np.arange(self.num_samples, dtype=np.float64) / self.sample_rate

        n = self.num_samples
        scipy_win_name, lobe_hw = WINDOW_CONFIG[self.window_type]
        window = get_window(scipy_win_name, n, fftbins=True)

        s1 = float(np.sum(window))          # Skalowanie amplitudy
        s2 = float(np.sum(window ** 2))     # Skalowanie mocy

        # Jednostronna transformata FFT
        fft_vals = np.fft.rfft(x * window)
        freqs_full = np.fft.rfftfreq(n, d=1.0 / self.sample_rate)
        df = self.sample_rate / n
        n_bins = len(fft_vals)

        # 1. Widmo amplitudowe [V_rms] -> [dBV]
        mag_vrms = np.abs(fft_vals) / s1
        if n % 2 == 0:
            mag_vrms[1:-1] *= np.sqrt(2.0)
        else:
            mag_vrms[1:] *= np.sqrt(2.0)

        mag_dbv_full = 20.0 * np.log10(np.maximum(mag_vrms, 1e-15))

        # 2. Widmo mocy jednostronnej [V^2] 
        power_full = (np.abs(fft_vals) ** 2) / (n * s2)
        if n % 2 == 0:
            power_full[1:-1] *= 2.0
        else:
            power_full[1:] *= 2.0

        # 3. Wykrycie składowej podstawowej
        ac_start = min(lobe_hw + 1, n_bins - 1)
        k_fund = ac_start + int(np.argmax(power_full[ac_start:]))
        f0_est = self._refine_peak_freq(mag_dbv_full, k_fund, df)

        fund_mask = np.zeros(n_bins, dtype=bool)
        f_lo = max(ac_start, k_fund - lobe_hw)
        f_hi = min(n_bins - 1, k_fund + lobe_hw)
        fund_mask[f_lo : f_hi + 1] = True

        # 4. Zlokalizowanie masek kolejnych harmonicznych
        harm_masks: dict[int, np.ndarray] = {}
        all_harm_mask = np.zeros(n_bins, dtype=bool)

        for h in range(2, self.max_harmonics + 1):
            k_h = int(round((h * f0_est) / df))
            if k_h - lobe_hw >= n_bins or k_h >= n_bins - 1:
                break
            h_lo = max(ac_start, k_h - lobe_hw)
            h_hi = min(n_bins - 1, k_h + lobe_hw)
            if np.any(fund_mask[h_lo : h_hi + 1]):
                continue
            mask_h = np.zeros(n_bins, dtype=bool)
            mask_h[h_lo : h_hi + 1] = True
            harm_masks[h] = mask_h
            all_harm_mask |= mask_h

        # 5. Estymacja mocy szumu z pozostałych prążków AC
        dc_mask = np.zeros(n_bins, dtype=bool)
        dc_mask[:ac_start] = True

        noise_mask = ~(dc_mask | fund_mask | all_harm_mask)
        n_ac_bins = n_bins - ac_start
        n_noise_bins = int(np.sum(noise_mask))

        if n_noise_bins > 0:
            mean_noise_bin_power = float(np.mean(power_full[noise_mask]))
            noise_power_total = mean_noise_bin_power * n_ac_bins
        else:
            mean_noise_bin_power = 0.0
            noise_power_total = 0.0

        # 6. Moc podstawowej i harmonicznych
        fund_power = max(
            0.0,
            float(np.sum(power_full[fund_mask])) - mean_noise_bin_power * int(np.sum(fund_mask)),
        )

        harmonic_powers: dict[int, float] = {}
        harm_power_total = 0.0
        for h, mask_h in harm_masks.items():
            p_h = max(
                0.0,
                float(np.sum(power_full[mask_h])) - mean_noise_bin_power * int(np.sum(mask_h)),
            )
            harmonic_powers[h] = p_h
            harm_power_total += p_h

        # 7. Obliczenie metryk: THD, SNR, SINAD
        eps = 1e-30
        if fund_power > eps:
            thd_ratio = np.sqrt(harm_power_total / fund_power)
            thd_percent = float(thd_ratio * 100.0)
            thd_db = float(10.0 * np.log10(harm_power_total / fund_power)) if harm_power_total > eps else float("-inf")
            snr_db = float(10.0 * np.log10(fund_power / noise_power_total)) if noise_power_total > eps else float("inf")
            nad_power = noise_power_total + harm_power_total
            sinad_db = float(10.0 * np.log10(fund_power / nad_power)) if nad_power > eps else float("inf")
        else:
            thd_percent = 0.0
            thd_db = float("-inf")
            snr_db = float("-inf")
            sinad_db = float("-inf")

        # 8. Wycięcie zakresu częstotliwości [start_freq, stop_freq]
        span_mask = (freqs_full >= self.start_freq) & (freqs_full <= self.stop_freq)

        result = MeasurementResult(
            freqs_span=freqs_full[span_mask],
            mag_dbv_span=mag_dbv_full[span_mask],
            freqs_full=freqs_full,
            mag_dbv_full=mag_dbv_full,
            time_axis=t,
            waveform=x,
            fundamental_freq_hz=f0_est,
            fundamental_vrms=float(np.sqrt(fund_power)),
            thd_percent=thd_percent,
            thd_db=thd_db,
            snr_db=snr_db,
            sinad_db=sinad_db,
            harmonic_powers=harmonic_powers,
        )
        self._last_result = result
        return result

    @property
    def last_result(self) -> MeasurementResult:
        if self._last_result is None:
            return self.measure()
        return self._last_result

    @staticmethod
    def _refine_peak_freq(mag_db: np.ndarray, k_peak: int, df: float) -> float:
        """Interpolacja paraboliczna położenia szczytu widma w skali logarytmicznej."""
        if k_peak <= 0 or k_peak >= len(mag_db) - 1:
            return k_peak * df
        y_m1 = mag_db[k_peak - 1]
        y_0 = mag_db[k_peak]
        y_p1 = mag_db[k_peak + 1]
        denom = y_m1 - 2.0 * y_0 + y_p1
        if abs(denom) < 1e-12:
            return k_peak * df
        delta = 0.5 * (y_m1 - y_p1) / denom
        delta = float(np.clip(delta, -0.5, 0.5))
        return (k_peak + delta) * df