import { expect, test } from '@playwright/test'
import { createHmac } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

// Seeded demo sign-in (synthetic; see backend/app/cli.py). Never valid in production:
// the seed command refuses to run there.
const EMAIL = 'coordinator@leesburg.test'
const PASSWORD = 'Synthetic-Demo-2026!'
const TOTP_SECRET = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'

function totp(secret: string, at = Date.now()): string {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'
  let bits = ''
  for (const ch of secret.replace(/=+$/, '')) bits += alphabet.indexOf(ch).toString(2).padStart(5, '0')
  const key = Buffer.from((bits.match(/.{8}/g) ?? []).map((b) => parseInt(b, 2)))
  const counter = Buffer.alloc(8)
  counter.writeBigUInt64BE(BigInt(Math.floor(at / 30_000)))
  const mac = createHmac('sha1', key).update(counter).digest()
  const offset = mac[mac.length - 1] & 0xf
  return String((mac.readUInt32BE(offset) & 0x7fffffff) % 1_000_000).padStart(6, '0')
}

test('coordinator verifies, fills a gap, approves and prints', async ({ page }) => {
  // Sign in with password and authenticator code.
  await page.goto('/')
  await page.getByLabel('Email').fill(EMAIL)
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Continue' }).click()
  await page.getByLabel(/6-digit code/).fill(totp(TOTP_SECRET))
  await page.getByRole('button', { name: 'Sign in' }).click()

  // Home screen is the exceptions queue.
  await expect(page.getByRole('heading', { name: 'Exceptions' })).toBeVisible()
  await expect(page.getByText('Coverage is inactive.')).toBeVisible()
  await expect(page.getByText(/Pre-authorization is required for D2740/).first()).toBeVisible()

  // Open an exception that needs gap-fill and paste a (synthetic) Trellis breakdown.
  await page.getByRole('link', { name: 'Marchetti, Anneliese' }).click()
  await expect(page.getByRole('heading', { name: /Gap-fill: get these from Cigna Dental/ })).toBeVisible()
  await expect(page.getByText('Estimate, not a guarantee of payment.')).toBeVisible()
  await expect(page.getByRole('button', { name: /^Approve/ })).toBeDisabled()
  const paste = readFileSync(join(__dirname, '../../backend/app/fixtures/extraction/trellis_cigna.txt'), 'utf8')
  await page.getByLabel('Pasted benefits text').fill(paste)
  await page.getByRole('button', { name: 'Read benefits' }).click()
  await expect(page.getByRole('status')).toContainText('Filled 2 requested fields')
  await expect(page.getByText('Ready to approve')).toBeVisible()

  // Every extracted value shows where it came from.
  await page.getByRole('button', { name: 'show source text' }).first().click()
  await expect(page.getByRole('dialog', { name: 'Source text' })).toContainText('Waiting Periods')
  await page.getByRole('button', { name: 'Close' }).click()

  // Manual edit is recorded as a manual source.
  await page.getByRole('button', { name: 'Edit Missing tooth clause' }).click()
  await page.getByLabel('Missing tooth clause', { exact: true }).selectOption('true')
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByText('Manual entry').first()).toBeVisible()

  // Diff view: uncheck one field, approve, and only the checked fields are written.
  const firstWrite = page.getByRole('checkbox', { name: /^Write Frequency: Bitewings/ })
  await expect(firstWrite).toBeChecked()
  await firstWrite.uncheck()
  const approve = page.getByRole('button', { name: /^Approve and write \d+ fields?$/ })
  const label = await approve.textContent()
  const count = Number(label?.match(/\d+/)?.[0])
  await approve.click()
  await expect(page.getByRole('status')).toContainText(`${count} fields written to Open Dental`)
  await expect(page.getByText(/^Approved .* fields written to Open Dental\.$/)).toBeVisible()

  // The breakdown PDF is served to the signed-in user.
  const pdf = await page.request.get(page.url().replace(/\/runs\/(\d+)$/, '/api/runs/$1/pdf'))
  expect(pdf.status()).toBe(200)
  expect(pdf.headers()['content-type']).toBe('application/pdf')

  // Bulk approve the clean verifications.
  await page.getByRole('link', { name: 'Exceptions' }).click()
  await page.getByRole('checkbox', { name: 'Select all' }).check()
  await page.getByRole('button', { name: /Approve selected \(\d+\)/ }).click()
  await expect(page.getByRole('status')).toContainText(/Approved \d+\./, { timeout: 60_000 })
  await expect(page.getByText('Nothing waiting for approval.')).toBeVisible()

  // The other Phase 1 screens load with seeded data.
  await page.getByRole('link', { name: 'Pre-auths' }).click()
  await expect(page.getByRole('link', { name: 'Whitlock, Algernon' }).first()).toBeVisible()
  await page.getByRole('link', { name: 'Recall' }).click()
  await expect(page.getByText('1 per 6 months').first()).toBeVisible()
  await page.getByRole('link', { name: 'Year-end' }).click()
  await expect(page.getByRole('link', { name: 'Quintanilla, Marisol' })).toBeVisible()
  await page.getByRole('link', { name: 'Huddle sheet' }).click()
  await expect(page.getByRole('heading', { name: 'Daily huddle sheet' })).toBeVisible()
  await page.getByRole('link', { name: 'Metrics' }).click()
  await expect(page.getByRole('heading', { name: 'Payer scorecard', exact: true })).toBeVisible()

  // Sign out ends the session.
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('button', { name: 'Continue' })).toBeVisible()
  expect((await page.request.get('/api/queue')).status()).toBe(401)
})
