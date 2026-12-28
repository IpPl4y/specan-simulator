using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net.Sockets;
using System.Text;

namespace SpecAnSim.IviDriver
{
    /// <summary>
    /// Warstwa transportowa SCPI over TCP/IP (raw socket).
    /// Obsługuje adresy w formacie VISA (np. TCPIP0::127.0.0.1::5025::SOCKET) oraz host:port.
    /// </summary>
    internal sealed class ScpiTcpTransport : IDisposable
    {
        private readonly object _sync = new object();
        private TcpClient _client;
        private StreamReader _reader;
        private StreamWriter _writer;
        private bool _disposed;

        public string ResourceName { get; private set; }
        public string Host { get; private set; }
        public int Port { get; private set; }
        public bool IsConnected => _client != null && _client.Connected;

        public ScpiTcpTransport(string resourceName, int timeoutMs = 5000)
        {
            if (string.IsNullOrWhiteSpace(resourceName))
                throw new ArgumentException("Nazwa zasobu nie może być pusta.", nameof(resourceName));

            ResourceName = resourceName.Trim();
            ParseResource(ResourceName, out string host, out int port);
            Host = host;
            Port = port;

            _client = new TcpClient();
            _client.ReceiveTimeout = timeoutMs;
            _client.SendTimeout = timeoutMs;
            _client.Connect(Host, Port);

            NetworkStream stream = _client.GetStream();
            Encoding utf8NoBom = new UTF8Encoding(false);
            _reader = new StreamReader(stream, utf8NoBom);
            _writer = new StreamWriter(stream, utf8NoBom)
            {
                NewLine = "\n",
                AutoFlush = true
            };
        }

        public void Write(string command)
        {
            lock (_sync)
            {
                EnsureOpen();
                _writer.WriteLine(command);
            }
        }

        public string Query(string command)
        {
            lock (_sync)
            {
                EnsureOpen();
                _writer.WriteLine(command);
                string line = _reader.ReadLine();
                if (line == null)
                    throw new IOException("Serwer SCPI zamknął połączenie przed odesłaniem odpowiedzi.");
                return line.Trim();
            }
        }

        public double QueryDouble(string command)
        {
            string raw = Query(command);
            return double.Parse(raw, NumberStyles.Float, CultureInfo.InvariantCulture);
        }

        public int QueryInt(string command)
        {
            string raw = Query(command);
            return int.Parse(raw, NumberStyles.Integer, CultureInfo.InvariantCulture);
        }

        public double[] QueryDoubleArray(string command)
        {
            string raw = Query(command);
            if (string.IsNullOrWhiteSpace(raw))
                return new double[0];

            string[] parts = raw.Split(',');
            var result = new List<double>(parts.Length);
            for (int i = 0; i < parts.Length; i++)
            {
                string token = parts[i].Trim();
                if (token.Length > 0)
                    result.Add(double.Parse(token, NumberStyles.Float, CultureInfo.InvariantCulture));
            }
            return result.ToArray();
        }

        public static string FormatDouble(double value)
        {
            return value.ToString("G17", CultureInfo.InvariantCulture);
        }

        private void EnsureOpen()
        {
            if (_disposed || _client == null || !_client.Connected)
                throw new InvalidOperationException("Połączenie z symulatorem SCPI jest zamknięte.");
        }

        private static void ParseResource(string resource, out string host, out int port)
        {
            // Format VISA: TCPIP0::127.0.0.1::5025::SOCKET
            if (resource.IndexOf("::", StringComparison.Ordinal) >= 0)
            {
                string[] parts = resource.Split(new[] { "::" }, StringSplitOptions.None);
                if (parts.Length >= 3 && int.TryParse(parts[2], out int visaPort))
                {
                    host = parts[1].Trim();
                    port = visaPort;
                    return;
                }
            }

            // Format skrócony: 127.0.0.1:5025
            string[] hostPort = resource.Split(':');
            if (hostPort.Length == 2 && int.TryParse(hostPort[1], out int simplePort))
            {
                host = hostPort[0].Trim();
                port = simplePort;
                return;
            }

            throw new FormatException(
                $"Nieobsługiwany format zasobu '{resource}'. Użyj np. 'TCPIP0::127.0.0.1::5025::SOCKET' lub '127.0.0.1:5025'."
            );
        }

        public void Dispose()
        {
            lock (_sync)
            {
                if (_disposed)
                    return;
                _disposed = true;
                try { _writer?.Dispose(); } catch { }
                try { _reader?.Dispose(); } catch { }
                try { _client?.Close(); } catch { }
                _writer = null;
                _reader = null;
                _client = null;
            }
        }
    }
}