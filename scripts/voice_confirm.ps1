param(
    [Parameter(Mandatory = $true)][string]$OutputPath,
    [string]$ConfigPath = (Join-Path $PSScriptRoot 'voice_confirm_config.json'),
    [string]$AudioPath = ''
)

$ErrorActionPreference = 'Stop'
$audioSource = 'microphone'
if ($AudioPath) { $audioSource = 'file' }
$synth = $null
$engine = $null

function Write-VoiceResult {
    param(
        [Parameter(Mandatory = $true)][hashtable]$Value
    )
    $json = $Value | ConvertTo-Json -Compress
    Set-Content -LiteralPath $OutputPath -Value $json -Encoding UTF8
}

try {
    Add-Type -AssemblyName System.Speech
    $config = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $culture = [System.Globalization.CultureInfo]::GetCultureInfo([string]$config.culture)

    $recognizerInfo = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() |
        Where-Object { $_.Culture.Name -eq $culture.Name } |
        Select-Object -First 1
    if ($null -eq $recognizerInfo) {
        throw "No speech recognizer is installed for culture $($culture.Name)."
    }

    $engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($recognizerInfo)
    $choices = New-Object System.Speech.Recognition.Choices
    foreach ($phrase in $config.phrases) {
        $choices.Add([string]$phrase.text)
    }
    $builder = New-Object System.Speech.Recognition.GrammarBuilder($choices)
    $builder.Culture = $culture
    $grammar = New-Object System.Speech.Recognition.Grammar($builder)
    $engine.LoadGrammar($grammar)
    $engine.InitialSilenceTimeout = [TimeSpan]::FromSeconds([double]$config.initial_silence_seconds)
    $engine.BabbleTimeout = [TimeSpan]::FromSeconds([double]$config.babble_timeout_seconds)
    $engine.EndSilenceTimeout = [TimeSpan]::FromSeconds([double]$config.end_silence_seconds)
    $engine.EndSilenceTimeoutAmbiguous = [TimeSpan]::FromSeconds([double]$config.end_silence_seconds)

    if ($AudioPath) {
        if (-not (Test-Path -LiteralPath $AudioPath -PathType Leaf)) {
            throw "Audio file not found: $AudioPath"
        }
        $engine.SetInputToWaveFile($AudioPath)
    } else {
        $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
        $voice = $synth.GetInstalledVoices() |
            Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -eq $culture.Name } |
            Where-Object { $_.VoiceInfo.Name -eq [string]$config.voice } |
            Select-Object -First 1
        if ($null -eq $voice) {
            $voice = $synth.GetInstalledVoices() |
                Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -eq $culture.Name } |
                Select-Object -First 1
        }
        if ($null -eq $voice) {
            throw "No speech synthesis voice is installed for culture $($culture.Name)."
        }
        $synth.SelectVoice($voice.VoiceInfo.Name)
        $synth.Rate = [int]$config.rate
        $synth.Volume = [int]$config.volume
        $synth.SetOutputToDefaultAudioDevice()
        $synth.Speak([string]$config.prompt)
        $synth.SetOutputToNull()
        $synth.Dispose()
        $synth = $null
        Start-Sleep -Milliseconds ([int]$config.pause_milliseconds)
        $engine.SetInputToDefaultAudioDevice()
    }

    $result = $engine.Recognize([TimeSpan]::FromSeconds([double]$config.listen_seconds))
    $payload = [ordered]@{
        success = ($null -ne $result)
        transcript = $(if ($null -ne $result) { $result.Text } else { $null })
        confidence = $(if ($null -ne $result) { [math]::Round([double]$result.Confidence, 4) } else { $null })
        audio_source = $audioSource
        prompt = $(if ($AudioPath) { $null } else { [string]$config.prompt })
    }
    Write-VoiceResult -Value $payload
} catch {
    $payload = [ordered]@{
        success = $false
        error = $_.Exception.Message
        audio_source = $audioSource
    }
    Write-VoiceResult -Value $payload
    exit 1
} finally {
    if ($null -ne $engine) {
        try { $engine.Dispose() } catch {}
    }
    if ($null -ne $synth) {
        try { $synth.Dispose() } catch {}
    }
}
