import numpy as np
import matplotlib.pyplot as plt

from simulator.dsp_engine import SpectrumAnalyzerDSP


def run_verification() -> None:
    dsp = SpectrumAnalyzerDSP()
    dsp.sample_rate = 100_000.0
    dsp.num_samples = 8192
    dsp.set_window("RECT")
    dsp.set_freq_span(0.0, 10_000.0)

    # Niesynchroniczna częstotliwość (celowy test wycieku widma)
    dsp.fund_freq = 1234.5
    dsp.fund_amp = 1.0          # V_peak -> V_rms = 0.7071 V, P_sig = 0.5 V^2
    dsp.set_harmonics({
        2: 0.10,                # -20 dBc
        3: 0.05,                # -26 dBc
    })
    dsp.noise_rms = 0.005       # P_noise = 2.5e-5 V^2
    dsp.seed = 42

    res = dsp.measure()

    # Wartości teoretyczne
    p_sig_theo = (dsp.fund_amp ** 2) / 2.0
    p_harm_theo = sum((a ** 2) / 2.0 for a in dsp.harmonics.values())
    p_noise_theo = dsp.noise_rms ** 2

    thd_pct_theo = np.sqrt(p_harm_theo / p_sig_theo) * 100.0
    thd_db_theo = 10.0 * np.log10(p_harm_theo / p_sig_theo)
    snr_db_theo = 10.0 * np.log10(p_sig_theo / p_noise_theo)

    print(f"=== WERYFIKACJA ANALITYCZNA (okno {dsp.window_type}) ===")
    print(f"f0:   teoria = {dsp.fund_freq:8.2f} Hz | symulator = {res.fundamental_freq_hz:8.2f} Hz")
    print(f"Vrms: teoria = {np.sqrt(p_sig_theo):8.4f} V  | symulator = {res.fundamental_vrms:8.4f} V")
    print(f"THD:  teoria = {thd_pct_theo:8.3f} %  | symulator = {res.thd_percent:8.3f} %")
    print(f"THD:  teoria = {thd_db_theo:8.2f} dB | symulator = {res.thd_db:8.2f} dB")
    print(f"SNR:  teoria = {snr_db_theo:8.2f} dB | symulator = {res.snr_db:8.2f} dB")

    # Porównanie z włączonym 14-bitowym ADC (bez szumu zewnętrznego)
    dsp.noise_rms = 0.0
    dsp.set_harmonics({})
    dsp.fund_amp = 2.49  # Blisko pełnej skali +-2.5 V
    dsp.adc_bits = 14
    dsp.adc_vrange = 2.5
    res_adc = dsp.measure()
    print("\n=== TEST KWANTYZACJI 14-BIT (Analog Discovery 2, pełna skala) ===")
    print(f"Teoretyczny limit 14-bit: ~86.04 dB | zmierzony SNR = {res_adc.snr_db:.2f} dB")

    # Wykres pierwszego pomiaru
    plt.figure(figsize=(10, 5))
    plt.plot(res.freqs_span, res.mag_dbv_span, linewidth=1.2)
    plt.title(
        f"Symulator Analizatora Widma | f0={res.fundamental_freq_hz:.1f} Hz | "
        f"THD={res.thd_percent:.2f}% | SNR={res.snr_db:.2f} dB"
    )
    plt.xlabel("Częstotliwość [Hz]")
    plt.ylabel("Amplituda [dBV]")
    plt.grid(True, linestyle="--", alpha=0.6)
    plt.ylim(-120, 10)
    plt.tight_layout()
    plt.show()


if __name__ == "__main__":
    run_verification()