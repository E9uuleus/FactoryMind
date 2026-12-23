import { test, expect } from '@playwright/test'
import { spawn, type ChildProcess } from 'node:child_process'
import { once } from 'node:events'
import { mkdtemp, rmdir, unlink } from 'node:fs/promises'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

async function reservePort() {
  const socket = createServer()
  socket.listen(0, '127.0.0.1')
  await once(socket, 'listening')
  const bound = socket.address()
  socket.close()
  await once(socket, 'close')
  if (!bound || typeof bound === 'string') throw new Error('未分配测试端口')
  return bound.port
}

test('执行中终止独立进程，重启可读历史，手动重试不重复执行', async ({ page }) => {
  test.setTimeout(80_000)
  const port = await reservePort()
  const origin = 'http://127.0.0.1:' + port
  const folder = await mkdtemp(join(tmpdir(), 'fm-s6-restart-'))
  const file = join(folder, 'workspace.sqlite3')
  let processUnderTest: ChildProcess | undefined
  const start = async () => {
    const worker = spawn('python', ['-B','-X','utf8','start_app.py','--mode','demo','--port', String(port)], {
      windowsHide: true, cwd: resolve('..'), stdio: 'ignore',
      env: { ...process.env, FACTORYMIND_VARIANT: 'A', FACTORYMIND_MODEL_MODE: 'replay', FACTORYMIND_DEMO_DB: file },
    })
    processUnderTest = worker
    await expect.poll(async () => {
      if (worker.exitCode != null) throw new Error('独立服务启动失败')
      return page.request.get(origin + '/readyz', { timeout: 1000 }).then(r => r.ok(), () => false)
    }, { timeout: 25_000 }).toBe(true)
  }
  const stop = async () => {
    const worker = processUnderTest
    if (!worker || worker.exitCode != null || worker.signalCode != null) return
    // 只终止本测试启动的 Python 子进程。没有优雅关停，保留最后一次提交的运行状态。
    const close = once(worker, 'close')
    worker.kill('SIGKILL')
    await close
    // Windows venv 启动器可能先于服务释放句柄。确认原监听器已退出再重用端口。
    await expect.poll(() => page.request.get(origin + '/healthz', { timeout: 750 })
      .then(() => false, () => true), { timeout: 6_000 }).toBe(true)
  }
  try {
    await start()
    let starts = 0
    page.on('request', r => { if (r.method() === 'POST' && r.url() === origin + '/api/v1/runs') starts++ })
    await page.goto(origin)
    const turns = page.locator('.turn')
    await page.getByRole('button', { name: '班次对账', exact: true }).click()
    await expect(turns.first().locator('.report')).toContainText('79.44%')
    await page.getByRole('button', { name: '减产分析', exact: true }).click()
    await expect(turns).toHaveCount(2)
    await expect(turns.last().locator('.steps')).toContainText('按设备核对产量')
    const orphan = await turns.last().getAttribute('data-run')
    await stop()
    await start()
    await page.reload()
    await expect(turns).toHaveCount(2)
    await expect(turns.first().locator('.report')).toContainText('79.44%')
    await expect(turns.last()).toHaveAttribute('data-status', 'interrupted')
    await expect(turns.last()).toHaveAttribute('data-run', orphan!)
    await expect(turns.last().locator('.report')).toHaveCount(0)
    expect(starts).toBe(2)
    await turns.last().getByRole('button', { name: '重试' }).click()
    await expect(turns).toHaveCount(3)
    await expect(turns.last().locator('.report')).toContainText('600 秒')
    expect(starts).toBe(3)
    expect(await turns.last().getAttribute('data-run')).not.toBe(orphan)
  } finally {
    await stop()
    for (const suffix of ['', '-journal', '-wal', '-shm']) {
      // 只重试本次创建的数据库及伴随文件。持续占用仍会使测试失败。
      await expect.poll(async () => {
        try {
          await unlink(file + suffix)
          return true
        } catch (e) {
          const code = (e as NodeJS.ErrnoException).code
          if (code === 'ENOENT') return true
          if (code === 'EBUSY' || code === 'EPERM') return false
          throw e
        }
      }, { timeout: 5_000 }).toBe(true)
    }
    await rmdir(folder)
  }
})
