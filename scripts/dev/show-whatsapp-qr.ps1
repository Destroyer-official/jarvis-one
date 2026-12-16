#Requires -Version 5.0
<#
.SYNOPSIS
Show an always-on-top, auto-refreshing WhatsApp pairing QR window.

.DESCRIPTION
The Baileys bridge rewrites artifacts/whatsapp/qr.png with a fresh QR every
~60 seconds while unpaired. Image viewers cache/display a stale copy, which
makes WhatsApp report "Couldn't link device". This window reloads the PNG
whenever its timestamp changes and shows the QR age.
#>
param([int]$RefreshMs = 1000)

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$script:qrPath = Join-Path $repo 'artifacts\whatsapp\qr.png'
$script:lastWrite = [datetime]::MinValue
$script:qrShownAt = Get-Date

$form = New-Object System.Windows.Forms.Form
$form.Text = 'JARVIS WhatsApp QR - scan from bot phone +91 80164 23198'
$form.Size = New-Object System.Drawing.Size(560, 660)
$form.StartPosition = 'CenterScreen'
$form.TopMost = $true
$form.BackColor = [System.Drawing.Color]::White

$label = New-Object System.Windows.Forms.Label
$label.Dock = 'Bottom'
$label.Height = 58
$label.TextAlign = 'MiddleCenter'
$label.Font = New-Object System.Drawing.Font('Segoe UI', 9)
$label.Text = 'Waiting for QR...'

$pic = New-Object System.Windows.Forms.PictureBox
$pic.Dock = 'Fill'
$pic.SizeMode = 'Zoom'
$pic.BackColor = [System.Drawing.Color]::White

$form.Controls.Add($pic)
$form.Controls.Add($label)

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = [Math]::Max(250, $RefreshMs)
$timer.Add_Tick({
    try {
        if (Test-Path $script:qrPath) {
            $info = Get-Item $script:qrPath
            if ($info.LastWriteTime -ne $script:lastWrite) {
                $fs = [System.IO.File]::Open($script:qrPath, 'Open', 'Read', 'ReadWrite')
                try {
                    $img = [System.Drawing.Image]::FromStream($fs)
                    $bmp = New-Object System.Drawing.Bitmap($img)
                    $img.Dispose()
                } finally {
                    $fs.Dispose()
                }
                $old = $pic.Image
                $pic.Image = $bmp
                if ($old) { $old.Dispose() }
                $script:lastWrite = $info.LastWriteTime
                $script:qrShownAt = Get-Date
            }
            $age = [int]((Get-Date) - $script:qrShownAt).TotalSeconds
            $label.Text = "Bot phone: +91 80164 23198`nWhatsApp > Settings > Linked devices > Link a device`nQR auto-refreshes (this QR shown ${age}s ago; fresh one every ~60s)"
        }
    } catch {
        $label.Text = "Reading QR... $($_.Exception.Message)"
    }
})
$form.Add_Shown({ $timer.Start() })
$form.Add_FormClosed({ $timer.Stop() })
[System.Windows.Forms.Application]::Run($form)
