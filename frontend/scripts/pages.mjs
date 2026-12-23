import { copyFileSync, writeFileSync } from 'node:fs'

// 显式列出静态站点资产。站点不包含后端、工作区、原始运行日志或配置。
copyFileSync('public-replay.json', 'pages/replay.json')
copyFileSync('../docs/demo/demo.mp4', 'pages/demo.mp4')
copyFileSync('../LICENSE', 'pages/LICENSE')
copyFileSync('THIRD_PARTY_NOTICES.md', 'pages/THIRD_PARTY_NOTICES.md')
writeFileSync('pages/.nojekyll', '')
