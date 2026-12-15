const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const validatorPath = path.join(__dirname, '..', '..', 'tileRequestValidator.js');
const casesPath = path.join(__dirname, '..', 'tile_url_cases.json');
const source = fs.readFileSync(validatorPath, 'utf8');
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
const context = { console: { log() {} } };
vm.createContext(context);
vm.runInContext(source, context, { filename: 'tileRequestValidator.js' });

function invoke(uri) {
    return context.handler({ request: { uri: uri } });
}

function jsonBody(response) {
    return JSON.parse(response.body);
}

for (const testCase of cases) {
    test(testCase.name, () => {
        const request = { uri: testCase.url };
        const response = context.handler({ request: request });
        const expected = testCase.cloudfront;

        if (expected.passThrough) {
            assert.equal(response, request);
            return;
        }

        assert.equal(response.statusCode, expected.statusCode);
        if (expected.location !== undefined) {
            assert.equal(response.headers.location.value, expected.location);
        }
        if (expected.bodyContains !== undefined) {
            assert.ok(
                jsonBody(response).message.includes(expected.bodyContains),
                `expected message to contain ${JSON.stringify(expected.bodyContains)}, got ${response.body}`
            );
        }
    });
}
