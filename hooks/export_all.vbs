' Export Mathcad Prime worksheets through the COM automation API.
' Usage: cscript //nologo export_all.vbs <manifest.txt> [keepopen]
' Manifest: one line per export, "<windows input path>|<windows output path>"
' The output format follows the extension (.xps works; .pdf needs a printer).
'
' keepopen: attach to an already running Mathcad window, close only the
'           worksheets this script opened, and never quit the application.
'
' Note: never set app.Visible = False. Under Wine that call hangs the WPF app.
Option Explicit

Dim manifest, keepOpen, fso, ts, line, parts, app, ws
Dim inFile, outFile, rc, before

manifest = WScript.Arguments(0)
keepOpen = False
If WScript.Arguments.Count > 1 Then
    keepOpen = (LCase(WScript.Arguments(1)) = "keepopen")
End If

Set fso = CreateObject("Scripting.FileSystemObject")
Set ts = fso.OpenTextFile(manifest, 1)

Set app = CreateObject("MathcadPrime.Application")
rc = 0

Do Until ts.AtEndOfStream
    line = Trim(ts.ReadLine)
    If Len(line) > 0 Then
        parts = Split(line, "|")
        inFile = parts(0)
        outFile = parts(1)
        WScript.Echo "open " & inFile
        before = app.Worksheets.Count
        On Error Resume Next
        app.Open inFile
        If Err.Number <> 0 Then
            WScript.Echo "ERROR open: " & Err.Description
            Err.Clear
            rc = 1
        Else
            Set ws = app.ActiveWorksheet
            If ws Is Nothing Then
                WScript.Echo "ERROR: no active worksheet"
                rc = 1
            Else
                ws.SaveAs outFile
                If Err.Number <> 0 Then
                    WScript.Echo "ERROR saveas: " & Err.Description
                    Err.Clear
                    rc = 1
                Else
                    WScript.Echo "OK " & outFile
                    If keepOpen Then
                        ' Only close it if opening created a new tab.
                        If app.Worksheets.Count > before Then ws.Close 2
                    Else
                        ws.Close 2 ' spDiscardChanges
                    End If
                End If
            End If
        End If
        Err.Clear
        On Error GoTo 0
    End If
Loop
ts.Close

If Not keepOpen Then
    On Error Resume Next
    app.Quit 2
    Err.Clear
    On Error GoTo 0
End If

WScript.Quit rc
