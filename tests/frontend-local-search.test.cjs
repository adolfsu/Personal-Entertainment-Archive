const { test } = require('node:test');
const assert = require('node:assert/strict');
const { create, timeCutoff } = require('../web/local-search.js');

const filters = {cat:'all', status:'all', time:'all', q:'', searchScope:'full'};

test('按本地日历筛选，闰日回退到去年二月末', () => {
  const leapDay = new Date(2024, 1, 29, 0, 15);
  assert.equal(timeCutoff('m12', leapDay), '2023-02-28');
  assert.equal(timeCutoff('m12', new Date(2026, 0, 1, 0, 15)), '2025-01-01');
  assert.equal(timeCutoff('m12', new Date(2026, 11, 31, 23, 50)), '2025-12-31');
  assert.equal(timeCutoff('y', leapDay), '2024-01-01');
  assert.equal(timeCutoff('y3', leapDay), '2021-01-01');
  assert.equal(timeCutoff('all'), null);
});

test('排序保留同分顺序，零分排在缺失评分之前，原始作品顺序不变', () => {
  const search = create();
  const works = Object.freeze([
    {id:'a', title:'D', createdAt:'2024-01-01', lastExperienceAt:'2026-03-02'},
    {id:'b', title:'B', rating:0, createdAt:'2026-01-01'},
    {id:'c', title:'A', rating:8, createdAt:'2025-02-01'},
    {id:'d', title:'C', rating:8},
  ]);
  const ids = sort => search.visibleWorks(works, {...filters, sort}).map(work => work.id);
  assert.deepEqual(ids('scoreAsc'), ['b','c','d','a']);
  assert.deepEqual(ids('scoreDesc'), ['c','d','b','a']);
  assert.deepEqual(ids('title'), ['c','b','d','a']);
  assert.deepEqual(ids('recent'), ['b','c','a','d']);
  assert.deepEqual(ids('activity'), ['a','b','c','d']);
});

test('系列标题包含原名，全文覆盖标签和简介', () => {
  const search = create();
  const series = [{id:'s', name:'合集', originalTitle:'Archive', summary:'山海', tags:['奇幻']}];
  assert.deepEqual(search.matchingSeries(series, '  aRCHive  ', 'title'), series);
  for (const query of ['山海', '奇幻']) {
    assert.deepEqual(search.matchingSeries(series, query, 'title'), []);
    assert.deepEqual(search.matchingSeries(series, query, 'full'), series);
  }
});

test('多词查询按空白分隔，允许跨字段和乱序，筛选范围及全文缓存仍有效', () => {
  let name = '第一季';
  const search = create(() => ({name}));
  const works = [
    {title:'远山', originalTitle:'Far Peaks', aliases:['雪国'], experiences:[{content:'雨夜'}], primarySeriesId:'s'},
    {title:'雨夜', aliases:['Far'], experiences:[{content:'独行'}]},
  ];
  assert.deepEqual(search.matchingWorks(works, ' 雪国　fAr  远山 ', 'title'), [works[0]]);
  assert.deepEqual(search.matchingWorks(works, '雨夜 远山', 'title'), []);
  assert.deepEqual(search.matchingWorks(works, '雨夜 独行 远山', 'full'), []);
  assert.deepEqual(search.matchingWorks(works, '第一季 远山 雨夜', 'full'), [works[0]]);
  name = '新系列';
  search.invalidate(works[0]);
  assert.deepEqual(search.matchingWorks(works, '第一季 雨夜', 'full'), []);
  assert.deepEqual(search.visibleWorks(works, {...filters, q:'新系列 雨夜'}), [works[0]]);
  const series = [{name:'天边', summary:'夏天', originalTitle:'Sky'}];
  assert.deepEqual(search.matchingSeries(series, 'sky 天边', 'title'), series);
  assert.deepEqual(search.matchingSeries(series, '夏天 天边', 'title'), []);
  assert.deepEqual(search.matchingSeries(series, '夏天 天边', 'full'), series);
});

test('旧作品可按主系列匹配，更名失效只影响当前档案的缓存', () => {
  const works = [{id:'w', title:'作品', primarySeriesId:'s'}];
  let name = '旧系列';
  const search = create(id => id === 's' ? {name} : null);
  const other = create(() => ({name:'另一个档案'}));
  assert.deepEqual(search.matchingWorks(works, name, 'title'), []);
  assert.deepEqual(search.matchingWorks(works, name, 'full'), works);
  assert.deepEqual(other.matchingWorks(works, '另一个档案', 'full'), works);
  name = '新系列';
  search.invalidate(works[0]);
  assert.deepEqual(search.matchingWorks(works, '旧系列', 'full'), []);
  assert.deepEqual(search.visibleWorks(works, {...filters, q:name}), works);
  assert.deepEqual(other.matchingWorks(works, '另一个档案', 'full'), works);
});

test('先筛选分类、状态和日期，全文只读取入选作品且可重复使用', () => {
  let reads = 0;
  const search = create();
  const start = new Date().getFullYear() + '-01-01';
  const works = [{}, {category:'movie'}, {status:'planned'}, {createdAt:''}].map((fields, i) => ({
    id:String(i), category:'book', status:'active', createdAt:start, ...fields,
    get summary() { reads++; return '关键词'; },
  }));
  const selected = {...filters, q:'关键词', cat:'book', status:'active', time:'y'};
  assert.deepEqual(search.visibleWorks(works, selected), [works[0]]);
  assert.deepEqual(search.visibleWorks(works, selected), [works[0]]);
  assert.equal(reads, 1);
});
