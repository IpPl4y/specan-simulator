using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using Ivi.Driver;
using Ivi.SpecAn;

namespace SpecAnSim.IviDriver
{
    /// <summary>
    /// Wyniki analizy harmonicznej i szumowej zwracane przez symulator (rozszerzenie specyficzne dla przyrządu).
    /// </summary>
    public sealed class SpecAnMetrics
    {
        public double FundamentalFreqHz { get; set; }
        public double FundamentalVrms { get; set; }
        public double ThdPercent { get; set; }
        public double ThdDb { get; set; }
        public double SnrDb { get; set; }
        public double SinadDb { get; set; }
    }

    /// <summary>
    /// Warstwa pośrednia (sterownik IVI.NET) implementująca oficjalny interfejs IIviSpecAn
    /// i tłumacząca wywołania C# na komendy SCPI wysyłane po TCP/IP do symulatora w Pythonie.
    /// </summary>
    public sealed class SpecAnSimDriver : IIviSpecAn
    {
        private readonly ScpiTcpTransport _transport;
        private readonly DriverOperationImpl _operation;
        private readonly DriverIdentityImpl _identity;
        private readonly DriverUtilityImpl _utility;
        private readonly FrequencyImpl _frequency;
        private readonly AcquisitionImpl _acquisition;
        private readonly TraceCollectionImpl _traces;
        private bool _disposed;

        public SpecAnSimDriver(string resourceName, bool idQuery = true, bool reset = false, int timeoutMs = 5000)
        {
            _transport = new ScpiTcpTransport(resourceName, timeoutMs);
            _operation = new DriverOperationImpl(resourceName);
            _identity = new DriverIdentityImpl(_transport);
            _utility = new DriverUtilityImpl(_transport);
            _frequency = new FrequencyImpl(_transport);
            _acquisition = new AcquisitionImpl();
            _traces = new TraceCollectionImpl(_transport, _frequency);

            if (idQuery)
            {
                _identity.RefreshFromInstrument();
            }

            if (reset)
            {
                _utility.Reset();
            }
        }

        // --- Właściwości i metody interfejsu IIviDriver ---

        public IIviDriverOperation DriverOperation => _operation;
        public IIviDriverIdentity Identity => _identity;
        public IIviDriverUtility Utility => _utility;

        public void Close()
        {
            Dispose();
        }

        public void Dispose()
        {
            if (_disposed)
                return;
            _disposed = true;
            _transport.Dispose();
        }

        public object GetService(Type serviceType)
        {
            if (serviceType == typeof(IIviSpecAn) || serviceType == typeof(IIviDriver))
                return this;
            return null;
        }

        public IIviSpecAnFrequency Frequency => _frequency;
        public IIviSpecAnAcquisition Acquisition => _acquisition;
        public IIviSpecAnTraceCollection Traces => _traces;

        // Obsługa funkcji nierozpoznawanych przez symulator
        public IIviSpecAnSweepCoupling SweepCoupling => throw new NotSupportedException("SweepCoupling nie jest obsługiwany przez symulator.");
        public IIviSpecAnLevel Level => throw new NotSupportedException("Level nie jest obsługiwany przez symulator.");
        public IIviSpecAnDisplay Display => throw new NotSupportedException("Display nie jest obsługiwany przez symulator.");
        public IIviSpecAnExternalMixer ExternalMixer => throw new NotSupportedException("ExternalMixer nie jest obsługiwany przez symulator.");
        public IIviSpecAnTrigger Trigger => throw new NotSupportedException("Trigger nie jest obsługiwany przez symulator.");
        public IIviSpecAnMarker Marker => throw new NotSupportedException("Marker nie jest obsługiwany przez symulator.");
        public IIviSpecAnPreselector Preselector => throw new NotSupportedException("Preselector nie jest obsługiwany przez symulator.");

        // Rozszerzenia specyficzne dla symulatora (generator testowy, parametry FFT, SNR/THD)

        /// <summary>
        /// Konfiguruje wbudowany generator sygnału testowego (SOUR:*).
        /// </summary>
        public void ConfigureSource(
            double fundamentalFreqHz,
            double amplitudeVpeak,
            double dcOffsetV = 0.0,
            IDictionary<int, double> harmonics = null,
            double noiseVrms = 0.0,
            int? seed = null)
        {
            _transport.Write("SOUR:FREQ " + ScpiTcpTransport.FormatDouble(fundamentalFreqHz));
            _transport.Write("SOUR:AMPL " + ScpiTcpTransport.FormatDouble(amplitudeVpeak));
            _transport.Write("SOUR:OFFS " + ScpiTcpTransport.FormatDouble(dcOffsetV));
            _transport.Write("SOUR:NOIS " + ScpiTcpTransport.FormatDouble(noiseVrms));

            if (harmonics == null || harmonics.Count == 0)
            {
                _transport.Write("SOUR:HARM NONE");
            }
            else
            {
                var pairs = new List<string>(harmonics.Count);
                foreach (var kv in harmonics)
                {
                    pairs.Add(string.Format(
                        CultureInfo.InvariantCulture,
                        "{0}:{1}",
                        kv.Key,
                        ScpiTcpTransport.FormatDouble(kv.Value)));
                }
                _transport.Write("SOUR:HARM " + string.Join(",", pairs));
            }

            _transport.Write(seed.HasValue
                ? "SOUR:SEED " + seed.Value.ToString(CultureInfo.InvariantCulture)
                : "SOUR:SEED NONE");
        }

        /// <summary>
        /// Konfiguruje tor akwizycji i parametry FFT (SENS:ACQ:SRAT, SENS:SWE:POIN, SENS:WIND).
        /// </summary>
        public void ConfigureAcquisition(double sampleRateHz, int numSamples, string windowType = "BLAC")
        {
            _transport.Write("SENS:ACQ:SRAT " + ScpiTcpTransport.FormatDouble(sampleRateHz));
            _transport.Write("SENS:SWE:POIN " + numSamples.ToString(CultureInfo.InvariantCulture));
            _transport.Write("SENS:WIND " + windowType.Trim().ToUpperInvariant());
        }

        /// <summary>
        /// Włącza lub wyłącza symulację kwantyzacji przetwornika ADC (np. 14 bitów, +-2.5 V jak w AD2).
        /// </summary>
        public void ConfigureAdc(int? bits, double vrange = 2.5)
        {
            if (bits.HasValue)
            {
                _transport.Write("SENS:ADC:BITS " + bits.Value.ToString(CultureInfo.InvariantCulture));
                _transport.Write("SENS:ADC:VRAN " + ScpiTcpTransport.FormatDouble(vrange));
            }
            else
            {
                _transport.Write("SENS:ADC:BITS OFF");
            }
        }

        /// <summary>
        /// Odczytuje wyznaczone przez przyrząd parametry f0, Vrms, THD, SNR i SINAD (CALC:MARK:*).
        /// </summary>
        public SpecAnMetrics ReadMetrics()
        {
            return new SpecAnMetrics
            {
                FundamentalFreqHz = _transport.QueryDouble("CALC:MARK:FREQ?"),
                FundamentalVrms = _transport.QueryDouble("CALC:MARK:VRMS?"),
                ThdPercent = _transport.QueryDouble("CALC:MARK:THD?"),
                ThdDb = _transport.QueryDouble("CALC:MARK:THD:DB?"),
                SnrDb = _transport.QueryDouble("CALC:MARK:SNR?"),
                SinadDb = _transport.QueryDouble("CALC:MARK:SINA?")
            };
        }

        // Wewnętrzne implementacje podinterfejsów IVI

        private sealed class DriverOperationImpl : IIviDriverOperation
        {
            public event EventHandler<WarningEventArgs> Warning { add { } remove { } }
            public event EventHandler<CoercionEventArgs> Coercion { add { } remove { } }
            public event EventHandler<InterchangeCheckWarningEventArgs> InterchangeCheckWarning { add { } remove { } }

            public DriverOperationImpl(string resourceDescriptor)
            {
                IOResourceDescriptor = resourceDescriptor;
                LogicalName = "SpecAnSim";
                DriverSetup = string.Empty;
                RangeCheck = true;
            }

            public string LogicalName { get; }
            public string IOResourceDescriptor { get; }
            public bool Cache { get; set; }
            public bool QueryInstrumentStatus { get; set; }
            public bool RangeCheck { get; set; }
            public bool Simulate { get; set; }
            public string DriverSetup { get; }

            public void ResetInterchangeCheck() { }
            public void InvalidateAllAttributes() { }
        }

        private sealed class DriverIdentityImpl : IIviDriverIdentity
        {
            private readonly ScpiTcpTransport _transport;
            private string _manufacturer = "KSP-PW";
            private string _model = "SpecAnSim";
            private string _firmware = "1.0.0";

            public DriverIdentityImpl(ScpiTcpTransport transport)
            {
                _transport = transport;
            }

            public void RefreshFromInstrument()
            {
                string idn = _transport.Query("*IDN?");
                string[] parts = idn.Split(',');
                if (parts.Length >= 1) _manufacturer = parts[0].Trim();
                if (parts.Length >= 2) _model = parts[1].Trim();
                if (parts.Length >= 4) _firmware = parts[3].Trim();
            }

            public string Description => "Sterownik IVI.NET (warstwa pośrednia SCPI/TCP) dla symulatora analizatora widma";
            public string Revision => "1.0.0";
            public string Vendor => "KSP-PW";
            public string InstrumentManufacturer => _manufacturer;
            public string InstrumentModel => _model;
            public string InstrumentFirmwareRevision => _firmware;
            public string Identifier => "SpecAnSim.IviDriver";
            public int SpecificationMajorVersion => 2;
            public int SpecificationMinorVersion => 0;

            public string[] GetSupportedInstrumentModels() => new[] { "SpecAnSim" };
            public string[] GetGroupCapabilities() => new[] { "IviSpecAnBase" };
        }

        private sealed class DriverUtilityImpl : IIviDriverUtility
        {
            private readonly ScpiTcpTransport _transport;

            public DriverUtilityImpl(ScpiTcpTransport transport)
            {
                _transport = transport;
            }

            public ErrorQueryResult ErrorQuery()
            {
                string raw = _transport.Query("SYST:ERR?");
                int comma = raw.IndexOf(',');
                if (comma < 0)
                    return new ErrorQueryResult(-1, raw);

                string codeStr = raw.Substring(0, comma).Trim();
                string msg = raw.Substring(comma + 1).Trim().Trim('"');
                int code = int.TryParse(codeStr, NumberStyles.Integer, CultureInfo.InvariantCulture, out int parsed)
                    ? parsed
                    : -1;
                return new ErrorQueryResult(code, msg);
            }

            public SelfTestResult SelfTest()
            {
                string opc = _transport.Query("*OPC?");
                return opc == "1"
                    ? new SelfTestResult(0, "Self-test passed")
                    : new SelfTestResult(1, "Unexpected *OPC? response: " + opc);
            }

            public void Disable() { }
            public void Reset() => _transport.Write("*RST");
            public void ResetWithDefaults() => _transport.Write("*RST");
            public IIviDriverLock Lock() => throw new NotSupportedException("Lock nie jest obsługiwany.");
            public IIviDriverLock Lock(PrecisionTimeSpan maxTime) => throw new NotSupportedException("Lock nie jest obsługiwany.");
        }

        private sealed class FrequencyImpl : IIviSpecAnFrequency
        {
            private readonly ScpiTcpTransport _transport;

            public FrequencyImpl(ScpiTcpTransport transport)
            {
                _transport = transport;
            }

            public double Start
            {
                get => _transport.QueryDouble("SENS:FREQ:STAR?");
                set => _transport.Write("SENS:FREQ:STAR " + ScpiTcpTransport.FormatDouble(value));
            }

            public double Stop
            {
                get => _transport.QueryDouble("SENS:FREQ:STOP?");
                set => _transport.Write("SENS:FREQ:STOP " + ScpiTcpTransport.FormatDouble(value));
            }

            public double Offset
            {
                get => 0.0;
                set
                {
                    if (Math.Abs(value) > 0.0)
                        throw new NotSupportedException("Offset częstotliwości nie jest obsługiwany.");
                }
            }

            public void ConfigureStartStop(double startFrequency, double stopFrequency)
            {
                if (stopFrequency <= startFrequency)
                    throw new ArgumentException("StopFrequency musi być większe niż StartFrequency.");

                double currentStop = Stop;
                if (startFrequency >= currentStop)
                {
                    Stop = stopFrequency;
                    Start = startFrequency;
                }
                else
                {
                    Start = startFrequency;
                    Stop = stopFrequency;
                }
            }

            public void ConfigureCenterSpan(double centerFrequency, double span)
            {
                if (span <= 0.0)
                    throw new ArgumentOutOfRangeException(nameof(span), "Span musi być dodatni.");

                double start = Math.Max(0.0, centerFrequency - 0.5 * span);
                double stop = centerFrequency + 0.5 * span;
                ConfigureStartStop(start, stop);
            }
        }

        private sealed class AcquisitionImpl : IIviSpecAnAcquisition
        {
            public bool SweepModeContinuous { get; set; }
            public int NumberOfSweeps { get; set; } = 1;
            public bool DetectorTypeAuto { get; set; } = true;
            public DetectorType DetectorType { get; set; } = default(DetectorType);
            public VerticalScale VerticalScale { get; set; } = default(VerticalScale);

            public void Configure(
                bool sweepModeContinuous,
                int numberOfSweeps,
                bool detectorTypeAuto,
                VerticalScale verticalScale)
            {
                SweepModeContinuous = sweepModeContinuous;
                NumberOfSweeps = numberOfSweeps;
                DetectorTypeAuto = detectorTypeAuto;
                VerticalScale = verticalScale;
            }

            public void Configure(
                bool sweepModeContinuous,
                int numberOfSweeps,
                DetectorType detectorType,
                VerticalScale verticalScale)
            {
                SweepModeContinuous = sweepModeContinuous;
                NumberOfSweeps = numberOfSweeps;
                DetectorTypeAuto = false;
                DetectorType = detectorType;
                VerticalScale = verticalScale;
            }
        }

        private sealed class TraceCollectionImpl : IIviSpecAnTraceCollection
        {
            private readonly ScpiTcpTransport _transport;
            private readonly FrequencyImpl _frequency;
            private readonly TraceImpl _trace1;

            public TraceCollectionImpl(ScpiTcpTransport transport, FrequencyImpl frequency)
            {
                _transport = transport;
                _frequency = frequency;
                _trace1 = new TraceImpl("Trace1", _transport, this);
            }

            public int Count => 1;

            public IIviSpecAnTrace this[string name]
            {
                get
                {
                    if (string.Equals(name, "Trace1", StringComparison.OrdinalIgnoreCase) ||
                        string.Equals(name, "TRAC1", StringComparison.OrdinalIgnoreCase))
                    {
                        return _trace1;
                    }
                    throw new ArgumentOutOfRangeException(nameof(name), $"Nieznany ślad '{name}'. Dostępny: 'Trace1'.");
                }
            }

            public IIviSpecAnTracesMath Math => throw new NotSupportedException("Traces.Math nie jest obsługiwane.");

            public void Abort() { }

            public ISpectrum<double> CreateSpectrum(int size)
            {
                return new Spectrum<double>(_frequency.Start, _frequency.Stop, size);
            }

            public void Initiate()
            {
                _transport.Write("INIT:IMM");
                _transport.Query("*OPC?");
            }

            public AcquisitionStatus AcquisitionStatus()
            {
                return Enum.TryParse("Complete", out AcquisitionStatus status)
                    ? status
                    : default(AcquisitionStatus);
            }

            public void SendSoftwareTrigger()
            {
                Initiate();
            }

            public IEnumerator<IIviSpecAnTrace> GetEnumerator()
            {
                yield return _trace1;
            }

            IEnumerator IEnumerable.GetEnumerator() => GetEnumerator();
        }

        private sealed class TraceImpl : IIviSpecAnTrace
        {
            private readonly ScpiTcpTransport _transport;
            private readonly TraceCollectionImpl _parent;

            public TraceImpl(string name, ScpiTcpTransport transport, TraceCollectionImpl parent)
            {
                Name = name;
                _transport = transport;
                _parent = parent;
                Type = Enum.TryParse("ClearWrite", out TraceType parsed) ? parsed : default(TraceType);
            }

            public string Name { get; }
            public TraceType Type { get; set; }

            public ISpectrum<double> ReadY(PrecisionTimeSpan maximumTime, ISpectrum<double> spectrum)
            {
                _parent.Initiate();
                return FetchY(spectrum);
            }

            public ISpectrum<double> FetchY(ISpectrum<double> spectrum)
            {
                double[] freqs = _transport.QueryDoubleArray("TRAC:FREQ?");
                double[] mags = _transport.QueryDoubleArray("TRAC:DATA?");

                double actualStart = freqs.Length > 0 ? freqs[0] : 0.0;
                double actualStop = freqs.Length > 0 ? freqs[freqs.Length - 1] : 0.0;

                if (spectrum == null || spectrum.Capacity < mags.Length)
                {
                    spectrum = new Spectrum<double>(actualStart, actualStop, mags.Length);
                }

                spectrum.Configure(actualStart, actualStop, mags.Length);
                spectrum.PutElements(mags);
                return spectrum;
            }

            public IWaveform<double> ReadY(PrecisionTimeSpan maximumTime, IWaveform<double> waveform)
                => throw new NotSupportedException("Użyj przeciążenia ReadY zwracającego ISpectrum<double>.");

            public IWaveform<double> FetchY(IWaveform<double> waveform)
                => throw new NotSupportedException("Użyj przeciążenia FetchY zwracającego ISpectrum<double>.");
        }
    }
}