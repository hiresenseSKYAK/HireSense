// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchJobs, fetchMarketInsights } from '../api/jobs'
import { getJobRecommendations } from '../api/career'
import { getResumeAnalysis } from '../utils/resumeStorage'
import type { Job } from '../types'
import HomePage from './HomePage'

vi.mock('../api/jobs', () => ({ fetchJobs: vi.fn(), fetchMarketInsights: vi.fn(), JOB_PAGE_SIZE: 20 }))
vi.mock('../api/career', () => ({ getJobRecommendations: vi.fn() }))
vi.mock('../utils/resumeStorage', () => ({ getResumeAnalysis: vi.fn() }))

Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })

const jobs: Job[] = [
  { id: 1, title: 'Junior Data Engineer', company: 'Zeta', location: 'Dallas, TX', type: 'Full-time', salary: 80000, tags: ['Python'], posted: '2026-09-20', firstSeenAt: '2026-09-25T10:00:00Z', badge: null, match: 0, logo: '', hybrid: 'Hybrid' },
  { id: 2, title: 'Software Engineer Intern', company: 'Alpha', location: 'Plano, TX', type: 'Internship', salary: 'Not listed', tags: ['TypeScript'], posted: '2026-09-22', firstSeenAt: '2026-09-26T10:00:00Z', badge: null, match: 0, logo: '', hybrid: 'On-site' },
]
const insights = { overview: { total_jobs: 2, remote_jobs: 0, hybrid_jobs: 1, onsite_jobs: 1 }, trending_skills: [], top_locations: [], top_companies: [] }

function pageOf(items: Job[], extra: { total?: number; page?: number } = {}) {
  return {
    items,
    total: extra.total ?? items.length,
    page: extra.page ?? 1,
    pageSize: 20,
    cities: ['Dallas', 'Plano'],
    sources: ['Direct employer listing', 'Handshake'],
    matchSummary: null,
  }
}

let root: Root | undefined

beforeEach(() => {
  vi.mocked(getResumeAnalysis).mockReturnValue(null)
  vi.mocked(fetchJobs).mockImplementation(async (params) => {
    if (params?.query === 'no-such-role') return pageOf([])
    if (params?.page === 2) return pageOf([jobs[1]], { total: 25, page: 2 })
    const items = params?.sort === 'company' ? [jobs[1], jobs[0]] : jobs
    return pageOf(items, { total: params?.pageSize === 20 && params.sort === 'company' ? items.length : 25 })
  })
  vi.mocked(fetchMarketInsights).mockResolvedValue(insights)
  vi.mocked(getJobRecommendations).mockResolvedValue({ items: [], ranking_source: 'deterministic', cached: false })
})

afterEach(() => {
  if (root) act(() => root?.unmount())
  root = undefined
  document.body.replaceChildren()
  vi.clearAllMocks()
  localStorage.clear()
})

async function renderPage() {
  const container = document.createElement('div')
  document.body.append(container)
  root = createRoot(container)
  await act(async () => {
    root?.render(<MemoryRouter><HomePage /></MemoryRouter>)
    await Promise.resolve()
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

function setValue(element: HTMLInputElement | HTMLSelectElement, value: string) {
  const prototype = element instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype
  act(() => {
    Object.getOwnPropertyDescriptor(prototype, 'value')?.set?.call(element, value)
    element.dispatchEvent(new Event('change', { bubbles: true }))
    element.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

async function settle(ms = 0) {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms))
  })
}

describe('Home job discovery', () => {
  it('searches, resets, and sorts the live feed with actionable controls', async () => {
    await renderPage()
    expect(document.querySelectorAll('article')).toHaveLength(2)
    expect(document.body.textContent).toContain('Showing 1–20 of 25')

    const search = document.querySelector<HTMLInputElement>('input[placeholder^="Search"]')!
    setValue(search, 'no-such-role')
    await settle(350)
    expect(document.body.textContent).toContain('No roles match those filters')

    const reset = Array.from(document.querySelectorAll('button')).find((button) => button.textContent?.includes('Reset search'))!
    act(() => reset.click())
    await settle()
    expect(document.querySelectorAll('article')).toHaveLength(2)

    const select = Array.from(document.querySelectorAll<HTMLSelectElement>('select')).find((item) => item.querySelector('option[value="company"]'))!
    setValue(select, 'company')
    await settle()
    expect(document.querySelector('article')?.textContent).toContain('Alpha')
  })

  it('filters by job source using the options the feed reports', async () => {
    await renderPage()
    const sourceButton = Array.from(document.querySelectorAll('button')).find((button) => button.textContent?.includes('Source'))!
    act(() => sourceButton.click())
    const handshake = Array.from(document.querySelectorAll('label')).find((label) => label.textContent?.includes('Handshake'))!
    expect(document.body.textContent).toContain('Direct employer listing')
    act(() => handshake.querySelector('input')?.click())
    await settle()
    expect(vi.mocked(fetchJobs).mock.lastCall?.[0]?.sources).toEqual(['Handshake'])
  })

  it('requests the next page instead of rendering the whole feed', async () => {
    await renderPage()
    const pageTwo = Array.from(document.querySelectorAll('button')).find((button) => button.textContent === '2')
    expect(pageTwo).toBeTruthy()
    act(() => pageTwo?.click())
    await settle()
    expect(vi.mocked(fetchJobs).mock.calls.some(([params]) => params?.page === 2)).toBe(true)
    expect(document.querySelectorAll('article')).toHaveLength(1)
    expect(document.body.textContent).toContain('Software Engineer Intern')
    expect(document.body.textContent).toContain('Showing 21–25 of 25')
  })

  it('defaults to newest posted and switches to resume ranking only with Best Match', async () => {
    vi.mocked(getResumeAnalysis).mockReturnValue({ parsed_data: { skills: ['Python'] } } as ReturnType<typeof getResumeAnalysis>)
    localStorage.setItem('hiresense_auth_session', JSON.stringify({ token: 'test', user: { id: 41 } }))
    vi.mocked(getJobRecommendations).mockResolvedValue({
      items: [{ ...jobs[0], priority: 'Strong fit', whyThisFits: 'Python appears in your resume and this posting.', topGap: 'AWS' }],
      ranking_source: 'deterministic', cached: false,
    })
    await renderPage()
    await settle()
    let calls = vi.mocked(fetchJobs).mock.calls
    expect(calls[calls.length - 1]?.[0]?.sort).toBe('newest-posted')
    expect(calls[calls.length - 1]?.[0]?.geo).toBeUndefined()
    expect(document.body.textContent).not.toContain('Recommended for you')
    expect(document.body.textContent).not.toContain('Use my resume')
    expect(document.body.textContent).not.toContain('Location scope')
    expect(document.querySelector('input[type="checkbox"]')).toBeNull()

    const sort = [...document.querySelectorAll('select')].find((select) => select.querySelector('option[value="best-match"]'))!
    setValue(sort, 'best-match')
    await settle()
    calls = vi.mocked(fetchJobs).mock.calls
    expect(calls[calls.length - 1]?.[0]?.sort).toBe('best-match')
    expect(calls[calls.length - 1]?.[0]?.skills).toContain('Python')
    expect(document.body.textContent).toContain('Recommended for you')
    expect(document.body.textContent).toContain('Python appears in your resume')
  })
})
