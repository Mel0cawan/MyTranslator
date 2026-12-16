# Execute na raiz do projeto em um PowerShell com o Visual Studio C++ instalado.
$ErrorActionPreference = 'Stop'
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) { throw 'Instale as ferramentas de desenvolvimento em C++ do Visual Studio.' }
$env:MYT_VS = Join-Path $vs 'Common7\Tools\VsDevCmd.bat'
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    $sdk = '.venv\reshade-sdk\include'
    New-Item -Path $sdk, 'reshade\bin' -ItemType Directory -Force | Out-Null
    $headers = 'reshade.hpp','reshade_api.hpp','reshade_api_device.hpp','reshade_api_format.hpp',
               'reshade_api_pipeline.hpp','reshade_api_resource.hpp','reshade_events.hpp','reshade_overlay.hpp'
    foreach ($header in ($headers + @('imgui.h','imconfig.h'))) {
        $repo = if ($header.EndsWith('.hpp')) { 'crosire/reshade/v6.8.0/include' }
                else { 'ocornut/imgui/3912b3d9a9c1b3f17431aebafd86d2f40ee6e59c' }
        if (!(Test-Path "$sdk\$header")) {
            Invoke-WebRequest "https://raw.githubusercontent.com/$repo/$header" -OutFile "$sdk\$header"
        }
    }
    foreach ($arch in 'x64','x86') {
        $env:MYT_ARCH = $arch
        $env:MYT_BITS = if ($arch -eq 'x64') { '64' } else { '32' }
        cmd.exe /d /c 'call "%MYT_VS%" -arch=%MYT_ARCH% -no_logo && cl /nologo /std:c++17 /EHsc /LD /O2 /MT /I.venv\reshade-sdk\include reshade\MyTranslator.cpp /Fo.venv\reshade-sdk\MyTranslator.obj /link user32.lib delayimp.lib /DELAYLOAD:opengl32.dll /IMPLIB:.venv\reshade-sdk\MyTranslator.lib /OUT:reshade\bin\MyTranslator.addon%MYT_BITS%'
        if ($LASTEXITCODE) { throw "Falha ao compilar para $arch." }
    }
} finally {
    Pop-Location
    Remove-Item Env:MYT_ARCH, Env:MYT_BITS, Env:MYT_VS -ErrorAction SilentlyContinue
}
