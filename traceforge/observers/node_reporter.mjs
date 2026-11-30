// Node's isolated test workers send stdout as test:stdout events rather than
// writing it to this reporter stream. Never forward those events to stdout.
export default async function* observe(events) {
  for await (const {type, data} of events) {
    if (type === 'test:stdout' || type === 'test:stderr') {
      process.stderr.write(data.message);
    } else if ((type === 'test:pass' || type === 'test:fail') && data.name !== data.file && data.details?.type === 'test') {
      yield JSON.stringify({
        type, file: data.file, line: data.line, column: data.column,
        name: data.name, skip: Boolean(data.skip || data.todo),
      }) + '\n';
    } else if (type === 'test:summary' && !data.file) {
      yield JSON.stringify({type, success: data.success, counts: data.counts}) + '\n';
    }
  }
}
