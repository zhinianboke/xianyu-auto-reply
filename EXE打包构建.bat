@echo off
setlocal
cd /d "%~dp0"

echo ============================================
echo   Xianyu Auto Reply - Windows Installer
echo ============================================
echo.

where node >nul 2>&1
if errorlevel 1 (
    echo ERROR: Node.js 20 or later is required.
    goto :failed
)
where npm >nul 2>&1
if errorlevel 1 (
    echo ERROR: npm was not found.
    goto :failed
)

echo [1/2] Installing locked frontend dependencies...
pushd frontend
call npm ci --no-audit --no-fund
set "BUILD_RESULT=%ERRORLEVEL%"
popd
if not "%BUILD_RESULT%"=="0" (
    echo ERROR: npm ci failed with code %BUILD_RESULT%.
    goto :failed
)

echo.
echo [2/2] Preparing offline resources and building NSIS/MSI installers...
pushd frontend
call npm run tauri:build -- --bundles nsis,msi
set "BUILD_RESULT=%ERRORLEVEL%"
popd
if not "%BUILD_RESULT%"=="0" (
    echo ERROR: Installer build failed with code %BUILD_RESULT%.
    goto :failed
)

echo.
echo Build completed.
echo NSIS: frontend\src-tauri\target\x86_64-pc-windows-msvc\release\bundle\nsis\
echo MSI:  frontend\src-tauri\target\x86_64-pc-windows-msvc\release\bundle\msi\
echo.
pause
exit /b 0

:failed
echo.
echo Build failed. Review the error above, then press any key to close.
pause
exit /b 1
