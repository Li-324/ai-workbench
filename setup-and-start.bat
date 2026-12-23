@echo off
rem Insight Workbench - first-time setup wizard (API Key / Feishu Webhook) then start
rem Double-click to open the wizard.
rem CLI: setup-and-start.bat -ApiKey "sk-..." -FeishuWebhook "https://..." -SaveOnly
powershell -NoProfile -ExecutionPolicy Bypass -STA -File "%~dp0scripts\setup-wizard.ps1" %*
