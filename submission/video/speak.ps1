# Local speech only (Windows SAPI). Nothing is sent to an online service.
param([string]$In, [string]$OutDir, [int]$Rate = 1)
Add-Type -AssemblyName System.Speech
$lines = [IO.File]::ReadAllText($In, [Text.Encoding]::UTF8) | ConvertFrom-Json
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(44100, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice('Microsoft Heami Desktop')
$s.Rate = $Rate
$i = 0
foreach ($line in $lines) {
  $s.SetOutputToWaveFile((Join-Path $OutDir ('{0:d2}.wav' -f $i)), $fmt)
  $s.Speak([string]$line)
  $i++
}
$s.Dispose()
