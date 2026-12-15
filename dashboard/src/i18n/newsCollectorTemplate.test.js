import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import process from 'node:process';
import { describe, expect, it } from 'vitest';
import enNewsCollector from './locales/en/newsCollector.json';
import arNewsCollector from './locales/ar/newsCollector.json';

// The workflow page translates a template topic description or indicator
// name/unit only while the stored text equals the English locale's copy of it
// (NewsCollectorWorkflowPage.jsx, templateText). These keep that copy in step
// with storage/prompts/: an edited template that is not mirrored here would
// silently show in English in every other language.
function template(name) {
  // Vitest runs from dashboard/; the templates live in the repo's storage/prompts/.
  return JSON.parse(readFileSync(resolve(process.cwd(), '..', 'storage', 'prompts', name), 'utf8'));
}

const english = enNewsCollector.workflow.template;
const arabic = arNewsCollector.workflow.template;

describe('news collector template text', () => {
  it('has every template topic description, word for word', () => {
    const topics = template('news_collector_topics.default.json');
    expect(english.topicDescriptions).toEqual(Object.fromEntries(topics.map((topic) => [topic.key, topic.description])));
  });

  it('has every indicator name and unit, word for word', () => {
    const targets = template('news_collector_indicators.default.json');
    expect(english.indicatorNames).toEqual(Object.fromEntries(targets.map((target) => [target.key, target.name])));
    expect(english.indicatorUnits).toEqual(
      Object.fromEntries(targets.filter((target) => target.unit).map((target) => [target.key, target.unit])),
    );
  });

  it('translates every template entry into Arabic', () => {
    for (const group of ['topicDescriptions', 'indicatorNames', 'indicatorUnits']) {
      expect(Object.keys(arabic[group]).sort()).toEqual(Object.keys(english[group]).sort());
    }
  });
});
