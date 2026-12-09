import { useState } from 'react'
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { RunAnalysisButton, RunAnalysisChoiceModal } from './CompetitorRunAnalysis.jsx'

// The real `run` comes from useRunAnalysis; only the pieces the trigger and
// the dialog read are needed here.
function Harness({ runAnalysis = vi.fn(), collectedCount = 0, documents = null }) {
  const [showRunChoice, setShowRunChoice] = useState(false)
  const [scope, setScope] = useState('all')
  const [includeCollected, setIncludeCollected] = useState(false)
  const run = {
    analyzing: false,
    showRunChoice,
    setShowRunChoice,
    scope,
    setScope,
    pendingDocuments: [],
    eligibleDocuments: documents ?? [{ id: 1, original_filename: 'report.pdf', approved_article_count: 3 }],
    collectedCount,
    includeCollected,
    setIncludeCollected,
    selectedDocumentIds: [],
    setSelectedDocumentIds: vi.fn(),
    runAnalysis,
  }
  return (
    <>
      <RunAnalysisButton run={run} />
      <RunAnalysisChoiceModal run={run} />
    </>
  )
}

const openFromTrigger = () => {
  const trigger = screen.getByRole('button', { name: 'Run analysis' })
  trigger.focus()
  fireEvent.click(trigger)
  return trigger
}

describe('RunAnalysisChoiceModal', () => {
  it('opens on the chosen scope and is labelled by its own title', () => {
    render(<Harness />)
    openFromTrigger()
    expect(screen.getByRole('dialog', { name: 'Run analysis' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /All documents/ })).toHaveFocus()
  })

  it('keeps Tab inside, closes on Escape, and returns focus to the trigger', () => {
    render(<Harness />)
    const trigger = openFromTrigger()
    const cancel = screen.getByRole('button', { name: 'Cancel' })

    cancel.focus()
    fireEvent.keyDown(document.activeElement, { key: 'Tab' })
    expect(screen.getByRole('button', { name: 'Close dialog' })).toHaveFocus()
    fireEvent.keyDown(document.activeElement, { key: 'Tab', shiftKey: true })
    expect(cancel).toHaveFocus()

    fireEvent.keyDown(document.activeElement, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(trigger).toHaveFocus()
  })

  it('returns focus to the trigger after Cancel', () => {
    const runAnalysis = vi.fn()
    render(<Harness runAnalysis={runAnalysis} />)
    const trigger = openFromTrigger()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(trigger).toHaveFocus()
    expect(runAnalysis).not.toHaveBeenCalled()
  })
})

describe('collected articles in a competitor run', () => {
  it('offers no collected option when the project has none', () => {
    render(<Harness />)
    openFromTrigger()
    expect(screen.queryByRole('checkbox', { name: /collected/i })).not.toBeInTheDocument()
  })

  it('is off by default and lets a study with no documents run on collected articles', () => {
    render(<Harness collectedCount={4} documents={[]} />)
    openFromTrigger()
    const box = screen.getByRole('checkbox', { name: /Include 4 collected articles/ })
    expect(box).not.toBeChecked()
    expect(screen.getByRole('button', { name: /Analyze 0 documents/ })).toBeDisabled()
    fireEvent.click(box)
    expect(screen.getByRole('button', { name: /and collected articles/ })).toBeEnabled()
  })
})
