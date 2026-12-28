using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using Ivi.Driver;
using Ivi.SpecAn;
using SpecAnSim.IviDriver;

namespace SpecAnSim.Client
{
    internal static class Program
    {
        private const double ScpiInfThreshold = 9.9e37;

        private static void Main(string[] args)
        {
            string resource = args.Length > 0
                ? args[0]
                : "TCPIP0::127.0.0.1::5025::SOCKET";

            Console.WriteLine("Łączenie z zasobem: " + resource);

            try
            {
                using (var driver = new SpecAnSimDriver(resource, idQuery: true, reset: true))
                {
                    // 1. Konfiguracja generatora testowego i toru FFT (rozszerzenia symulatora)
                    driver.ConfigureSource(
                        fundamentalFreqHz: 1234.5,
                        amplitudeVpeak: 1.0,
                        dcOffsetV: 0.0,
                        harmonics: new Dictionary<int, double>
                        {
                            { 2, 0.10 },
                            { 3, 0.05 }
                        },
                        noiseVrms: 0.005,
                        seed: 42);

                    driver.ConfigureAcquisition(
                        sampleRateHz: 100000.0,
                        numSamples: 8192,
                        windowType: "BLAC");

                    // 2. Właściwy pomiar widma wyłącznie przez standardowy interfejs IIviSpecAn
                    ISpectrum<double> spectrum = RunStandardIviMeasurement(
                        driver,
                        startFreqHz: 0.0,
                        stopFreqHz: 10000.0);

                    // 3. Odczyt parametrów SNR/THD i sprawdzenie kolejki błędów przez IIviSpecAn
                    SpecAnMetrics metrics = driver.ReadMetrics();
                    List<ErrorQueryResult> errors = DrainErrors(driver);

                    PrintResults(driver, spectrum, metrics, errors);
                    SaveSpectrumCsv("spectrum_ivi.csv", spectrum);
                }
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("[BŁĄD] " + ex.Message);
            }

            Console.WriteLine("\nNaciśnij dowolny klawisz, aby zakończyć...");
            Console.ReadKey();
        }

        /// <summary>
        /// Procedura pomiarowa zależna od standardowego interfejsu IIviSpecAn
        /// </summary>
        private static ISpectrum<double> RunStandardIviMeasurement(
            IIviSpecAn specAn,
            double startFreqHz,
            double stopFreqHz)
        {
            Console.WriteLine(string.Format(
                "Połączono (IVI):    {0}, {1}, FW {2}",
                specAn.Identity.InstrumentManufacturer,
                specAn.Identity.InstrumentModel,
                specAn.Identity.InstrumentFirmwareRevision));

            specAn.Frequency.ConfigureStartStop(startFreqHz, stopFreqHz);

            IIviSpecAnTrace trace = specAn.Traces["Trace1"];
            ISpectrum<double> spectrum = trace.ReadY(PrecisionTimeSpan.FromSeconds(5.0), (ISpectrum<double>)null);
            return spectrum;
        }

        private static List<ErrorQueryResult> DrainErrors(IIviSpecAn specAn)
        {
            var errors = new List<ErrorQueryResult>();
            for (int i = 0; i < 50; i++)
            {
                ErrorQueryResult err = specAn.Utility.ErrorQuery();
                if (err.Code == 0)
                    break;
                errors.Add(err);
            }
            return errors;
        }

        private static void PrintResults(
            IIviSpecAn specAn,
            ISpectrum<double> spectrum,
            SpecAnMetrics metrics,
            List<ErrorQueryResult> errors)
        {
            double[] mags = spectrum.GetAllElements();

            // Znalezienie szczytu w pobranym śladzie ISpectrum<double>
            int peakIdx = 0;
            for (int i = 1; i < mags.Length; i++)
            {
                if (mags[i] > mags[peakIdx])
                    peakIdx = i;
            }
            double peakFreq = spectrum.StartFrequency + peakIdx * spectrum.FrequencyStep;

            Console.WriteLine("\n=== WYNIKI POMIARU (C# + IVI IIviSpecAn) ===");
            Console.WriteLine($"Sterownik IVI:        {specAn.Identity.Identifier} (v{specAn.Identity.Revision})");
            Console.WriteLine($"Zakres śladu:         {spectrum.StartFrequency:F2} Hz .. {spectrum.StopFrequency:F2} Hz (krok {spectrum.FrequencyStep:F3} Hz)");
            Console.WriteLine($"Liczba punktów widma: {spectrum.ValidPointCount}");
            Console.WriteLine($"Szczyt śladu:         {mags[peakIdx]:F2} dBV @ {peakFreq:F2} Hz");
            Console.WriteLine($"f0 (wykryta):         {FormatMetric(metrics.FundamentalFreqHz, "Hz", 2)}");
            Console.WriteLine($"Vrms (podstawowa):    {FormatMetric(metrics.FundamentalVrms, "V", 4)}");
            Console.WriteLine($"THD [%]:              {FormatMetric(metrics.ThdPercent, "%", 3)}");
            Console.WriteLine($"THD [dB]:             {FormatMetric(metrics.ThdDb, "dB", 2)}");
            Console.WriteLine($"SNR [dB]:             {FormatMetric(metrics.SnrDb, "dB", 2)}");
            Console.WriteLine($"SINAD [dB]:           {FormatMetric(metrics.SinadDb, "dB", 2)}");

            if (errors.Count == 0)
            {
                Console.WriteLine("\nKolejka błędów IVI:   0, \"No error\"");
            }
            else
            {
                Console.WriteLine("\n[!] Wykryto błędy w kolejce przyrządu:");
                foreach (var err in errors)
                {
                    Console.WriteLine($"    {err.Code}, \"{err.Message}\"");
                }
            }
        }

        private static void SaveSpectrumCsv(string path, ISpectrum<double> spectrum)
        {
            double[] mags = spectrum.GetAllElements();
            using (var writer = new StreamWriter(path))
            {
                writer.WriteLine("Frequency_Hz,Magnitude_dBV");
                for (int i = 0; i < mags.Length; i++)
                {
                    double freq = spectrum.StartFrequency + i * spectrum.FrequencyStep;
                    writer.WriteLine(string.Format(
                        CultureInfo.InvariantCulture,
                        "{0:F3},{1:F4}",
                        freq,
                        mags[i]));
                }
            }
            Console.WriteLine("Zapisano ślad widma:  " + Path.GetFullPath(path));
        }

        private static string FormatMetric(double value, string unit, int decimals)
        {
            if (value >= ScpiInfThreshold) return "+inf " + unit;
            if (value <= -ScpiInfThreshold) return "-inf " + unit;
            return value.ToString("F" + decimals, CultureInfo.InvariantCulture) + " " + unit;
        }
    }
}