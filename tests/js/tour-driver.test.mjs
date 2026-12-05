import assert from 'node:assert/strict';
import test from 'node:test';

import { pickResumeStep, restartTour } from '../../static/js/tour-driver.mjs';

function createStubDriver({ active = false } = {}) {
  const calls = [];
  const driver = {
    calls,
    isActive() {
      calls.push('isActive');
      return active;
    },
    destroy() {
      calls.push('destroy');
      active = false;
    },
    setSteps(steps) {
      calls.push('setSteps');
      driver.steps = steps;
    },
    drive(index) {
      calls.push(`drive:${index}`);
      active = true;
    },
  };
  return driver;
}

test('restartTour destroys the running tour before swapping its steps', () => {
  const driver = createStubDriver({ active: true });

  restartTour(driver, ['first']);

  assert.deepEqual(driver.calls, [
    'isActive',
    'destroy',
    'setSteps',
    'drive:0',
  ]);
  assert.deepEqual(driver.steps, ['first']);
});

test('restartTour leaves an idle driver alone', () => {
  const driver = createStubDriver({ active: false });

  restartTour(driver, ['first', 'second'], 1);

  assert.deepEqual(driver.calls, ['isActive', 'setSteps', 'drive:1']);
  assert.equal(driver.calls.includes('destroy'), false);
});

const steps = ['zero', 'one', 'two', 'three'];

test('pickResumeStep moves forward past an unavailable step', () => {
  const resume = pickResumeStep(
    steps,
    1,
    1,
    (step) => step !== 'one' && step !== 'two',
  );

  assert.deepEqual(resume.steps, ['zero', 'three']);
  assert.equal(resume.index, 1);
});

test('pickResumeStep moves back past an unavailable step', () => {
  const resume = pickResumeStep(steps, 2, -1, (step) => step !== 'one');

  assert.deepEqual(resume.steps, ['zero', 'three']);
  assert.equal(resume.steps[resume.index], 'zero');
});

test('pickResumeStep falls forward when the backward step is gone too', () => {
  const resume = pickResumeStep(steps, 1, -1, (step) => step !== 'zero');

  assert.deepEqual(resume.steps, ['two', 'three']);
  assert.equal(resume.steps[resume.index], 'two');
});

test('pickResumeStep reports nothing to resume when every step is gone', () => {
  assert.equal(
    pickResumeStep(steps, 1, 1, () => false),
    null,
  );
});
