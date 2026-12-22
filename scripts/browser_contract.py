"""Verify that the UI presents server verdicts without changing their meaning."""
import copy
import json
import mimetypes
import os
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect

root=Path(__file__).resolve().parents[1]
build=Path(os.environ.get('MEDIKA_UI_STATIC',root/'static'))
original_text='KLINIK CONTOH\nSURAT KETERANGAN SAKIT\nNama: Pasien Contoh\nDokumen rekaan <img src=x onerror="window.__injected=true">\n'+('Catatan dokumen rekaan dalam bahasa Indonesia.\n'*50)
base_record={'id':'MDK-UI-TEST','filename':'contoh.png','mime':'image/png','size':53291,'pages':1,'state':'completed','stage':'completed','model':'qwen-38','model_profile':'qwen-38','model_label':'DeepSeek V4.1 Flash (qwen-38)','ocr_text':original_text,'metrics':{'model_called':True,'total_ms':1200},'result':{'passed':False,'status':'fail','score':95,'max_score':100,'threshold':80,'fields':{'document_type':'sick_letter','summary':'Pasien Contoh memerlukan istirahat.'},'reasons':['Syarat wajib belum terpenuhi.'],'checks':[{'code':'patient_name','kind':'hard_gate','label':'Identitas pasien','passed':False,'status':'fail','detail':'Nama pasien belum dapat dicocokkan dengan teks dokumen.'},{'code':'authorization','kind':'weighted','passed':True,'status':'pass','points':35,'max_points':35,'detail':'QR/TTE dokter dan stempel fasilitas terlihat.'},{'code':'issuer_supporting_details','kind':'weighted','passed':False,'status':'partial','points':4,'max_points':7,'detail':'Nomor surat terbaca. <img src=x onerror="window.__injected=true">'}],'authenticity':'not_verified'}}
scenario={'record':copy.deepcopy(base_record),'uploads':0,'last_model':None,'removed':False,'poll_error':False,'provider_ready':True,'delete_error':False,'delete_requests':0}
base_record['result'].update(
    score_meaning='Skor administratif; bukan persentase keaslian.',
    explanation=[{'code':'patient_name','action':'Unggah dokumen asli. <img src=x onerror="window.__injected=true">'}],
    evidence={'rest_end':{'source':'calculated'},'patient_name':{'source':'transcription','quote':'Pasien <img src=x onerror="window.__injected=true">'}},
    verification_signals={'ai_detection':{'enabled':True,'status':'completed','score':0.01,'threshold':0.95}})
base_record['result']['checks'].append({'code':'facility_lookup','kind':'weighted','status':'fail','passed':False,'hard_fail':False,'points':0,'max_points':4,'assessment':'Tidak ditemukan','detail':'Pencarian Google Places belum menemukan kecocokan nama dan lokasi fasilitas.'})
base_record['result']['verification_signals']['directory_lookup']={'facility_status':'unverified','lookup_enabled':True,'lookup_attempts':[{'provider':'google_places_live','status':'completed','candidate_count':0}]}
base_record['result']['explanation'].append({'code':'authorization','status':'pass','rule':'Signature or readable QR is required. <img src=x onerror="window.__injected=true">','impact':'Contributes 35/35 points.','action':None,'evidence':[{'field':'stamp_text','value':'Fixture <img src=x onerror="window.__injected=true">','reading':{'quote':'Fixture'}}]})
base_record['result']['verification_signals']['ai_detection'].update(threshold_status='provisional_not_document_calibrated',pages=[{'page':1,'score':.01,'coverage_fraction':1.,'regions':[{'id':'region-1','role':'coverage','bbox':[0,0,1,1],'weight':1.,'score':.01}]}])
base_record['result']['fields']['rest_end']='2026-12-01'
base_record['result']['evidence']['patient_name']['ocr']={'status':'supported','page':1,'bbox':[.1,.1,.8,.2],
    'text':'Pasien <img src=x onerror="window.__injected=true">'}
errors=[]
requests=[]
def handle(route):
    request=route.request
    path=urlsplit(request.url).path
    requests.append(request.url)
    if path=='/':
        route.fulfill(path=str(build/'index.html'),content_type='text/html');return
    if path.startswith('/static/'):
        name=path.removeprefix('/static/')
        file=build/name
        if not file.is_file():file=root/'static'/name
        route.fulfill(path=str(file),content_type=mimetypes.guess_type(str(file))[0] or 'application/octet-stream');return
    if path=='/api/provider/check':
        assert request.headers.get('x-medika-request')=='dashboard'
        route.fulfill(json={'ready':scenario['provider_ready'],'model':'qwen-38','models':[
            {'id':'qwen-38','label':'DeepSeek V4.1 Flash (qwen-38)','description':'Large general VLM · API','default':True,'configured':True,'ready':scenario['provider_ready']},
        ]});return
    if path=='/api/runs' and request.method=='POST':
        assert request.headers.get('x-medika-request')=='dashboard'
        body=request.post_data_buffer
        assert b'name="file"' in body and b'name="model"' in body
        assert b'name="search_provider"' not in body, 'Dashboard uploads must follow the server fallback policy.'
        assert b'qwen-38' in body
        scenario['last_model']='qwen-38'
        scenario['uploads']+=1
        route.fulfill(status=202,json={'id':'MDK-UI-TEST'});return
    if path=='/api/runs/MDK-UI-TEST' and request.method=='DELETE':
        assert request.headers.get('x-medika-request')=='dashboard'
        scenario['delete_requests']+=1
        if scenario['delete_error']:
            route.fulfill(status=503,json={'detail':'Service temporarily unavailable.'});return
        scenario['removed']=True;route.fulfill(json={'deleted':True});return
    if path=='/api/runs/MDK-UI-TEST':
        if scenario['poll_error']:
            route.abort();return
        route.fulfill(json=scenario['record']);return
    if path=='/api/runs/MDK-UI-TEST/ai-regions/1/region-1':
        route.fulfill(path=str(root/'samples/contoh-surat-sakit.png'),content_type='image/png');return
    if path=='/api/runs/MDK-UI-TEST/evidence/patient_name':
        route.fulfill(path=str(root/'samples/contoh-surat-sakit.png'),content_type='image/png');return
    raise AssertionError(path)

with sync_playwright() as p:
    browser=p.chromium.launch(headless=True,args=['--no-sandbox'])
    context=browser.new_context(viewport={'width':1440,'height':1000})
    context.route('http://rehat.test/**',handle)
    page=context.new_page()
    page.on('pageerror',lambda error:errors.append(str(error)))
    page.on('dialog',lambda dialog:(errors.append('Unexpected browser dialog'),dialog.dismiss()))
    page.goto('http://rehat.test',wait_until='networkidle')
    assert page.locator('#connection').count()==0
    assert page.locator('.brandbar').count()==0
    assert page.locator('#connection-notice').is_hidden()
    assert page.locator('html').get_attribute('lang')=='en'
    assert page.locator('footer').count()==0
    assert page.evaluate('document.fonts.check("14px Inter")')
    assert page.locator('.process-steps').count()==0
    assert page.locator('#motion-toggle').count()==0
    assert page.locator('.title-accent').evaluate('el=>getComputedStyle(el,"::after").backgroundColor')=='rgb(249, 178, 24)'
    assert page.locator('#intake-title').evaluate('el=>parseFloat(getComputedStyle(el).fontSize)')>=42
    assert page.locator('.hero-scene').bounding_box()['width']>=340
    assert page.locator('#add-file').evaluate('el=>getComputedStyle(el).backgroundColor')=='rgb(237, 125, 62)'
    assert page.locator('.scene-float').evaluate('el=>getComputedStyle(el).animationName')=='rehat-hero-float'
    assert page.locator('.scene-float').evaluate('el=>getComputedStyle(el).animationIterationCount')=='infinite'
    assert page.locator('.scene-float').evaluate('el=>parseFloat(getComputedStyle(el).animationDuration)')>=5
    page.wait_for_timeout(900)  # Let the entrance transition settle before measuring.
    # Both columns share the same dimensions, including a zoomed laptop viewport.
    for width,height in [(1900,1054),(1440,1000),(1268,708),(1024,768),(768,1024),(1000,500)]:
        page.set_viewport_size({'width':width,'height':height})
        card=page.locator('.intake-card').bounding_box()
        left=page.locator('.welcome-copy').bounding_box()
        art=page.locator('.hero-scene').bounding_box()
        assert abs(card['height']-left['height'])<2,(width,height,'unequal column height')
        assert abs(card['width']-left['width'])<2,(width,height,'unequal column width')
        assert abs(card['y']-left['y'])<2,(width,height,'unequal top alignment')
        assert art['x']>=left['x']-1 and art['x']+art['width']<=card['x']-16,(width,height,'art overlaps upload')
        assert card['height']<=601,(width,height,'upload too tall')
        if width>=1200:
            assert page.locator('#intake-title').evaluate('el=>parseFloat(getComputedStyle(el).fontSize)')>=54
    for width,height in [(1900,1054),(1440,1000),(1268,708),(768,1024),(390,844),(320,568),(1000,500)]:
        page.set_viewport_size({'width':width,'height':height})
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth && document.documentElement.scrollHeight<=innerHeight')
        button=page.locator('#add-file').bounding_box()
        assert button['y']>=0 and button['y']+button['height']<=height,(width,height,'Add file below fold')
    page.set_viewport_size({'width':1440,'height':1000})
    page.locator('#file-input').set_input_files({'name':'wrong.txt','mimeType':'text/plain','buffer':b'fictional'})
    expect(page.get_by_role('alert')).to_have_text('Please use JPG, PNG, WEBP, BMP, TIFF, GIF, HEIC, or PDF.')
    assert scenario['uploads']==0
    scenario['record'].update(state='running',stage='analyzing',result=None)
    page.locator('#file-input').set_input_files(str(root/'samples/contoh-bukti-pembayaran.png'))
    expect(page.locator('#result-progress')).to_be_visible()
    expect(page.locator('body')).to_have_attribute('data-phase','checking')
    assert scenario['uploads']==1,'Selecting a valid file must upload immediately without model selection.'
    assert scenario['last_model']=='qwen-38'
    assert page.locator('#upload-track').get_attribute('aria-valuenow') is None
    assert page.locator('.file-animation').evaluate('el=>getComputedStyle(el).animationName')=='rehat-file-arrive'
    assert page.locator('.scene-scan').evaluate('el=>getComputedStyle(el).animationName')=='rehat-hero-scan'
    scenario['record']=copy.deepcopy(base_record)
    expect(page.get_by_role('heading',name='Did not pass checks',exact=True)).to_be_visible()
    assert page.locator('#result-badge').inner_text()=='Not passed'
    assert page.get_by_text('Score 95/100',exact=True).is_visible()
    assert page.get_by_text('Sick leave letter',exact=True).is_visible()
    assert page.locator('#ocr-text').text_content()==original_text
    assert page.locator('#result-content .source-summary').count()==0
    assert page.locator('#ocr-text img').count()==0 and not page.evaluate('window.__injected || false')
    assert page.get_by_text('Lihat rincian',exact=True).count()==0
    assert page.locator('.criterion').count()==4
    assert page.locator('[data-check=facility_lookup] .criterion-status').text_content()=='Tidak ditemukan'
    assert page.locator('[data-check=facility_lookup] .criterion-points').text_content()=='0 / 4 points'
    assert page.locator('.facility-lookup').count()==0
    assert 'Faskes tidak ditemukan' not in page.locator('.result-metadata').inner_text()
    assert page.get_by_text('Required criteria',exact=True).is_visible()
    assert page.locator('[data-check=patient_name] .criterion-evidence').text_content()=='Nama pasien belum dapat dicocokkan dengan teks dokumen.'
    assert page.locator('[data-check=authorization] .criterion-points').text_content()=='35 / 35 points'
    assert page.locator('[data-check=issuer_supporting_details] .criterion-status').text_content()=='Partially met'
    assert page.locator('.considerations img').count()==0 and not page.evaluate('window.__injected || false')
    assert page.locator('.document-evidence img').count()==0
    assert page.locator('.criterion-action').text_content().startswith('Unggah dokumen asli.')
    assert page.locator('.document-evidence').count()==0
    assert page.locator('.ai-screening').is_visible()
    assert page.locator('.criterion-rule,.criterion-impact').count()==0
    assert page.get_by_text('Evidence used',exact=True).count()==0
    assert page.locator('.criterion-observations,.ai-coverage,.ai-area-preview,.evidence-crop').count()==0
    assert page.get_by_text('Examined pages and areas',exact=True).count()==0
    assert page.get_by_text('View patient reading area',exact=True).count()==0
    assert 'bukan bukti resmi penerbitan surat' not in page.locator('#result-content').inner_text()
    assert not page.evaluate('window.__injected || false')
    assert 'True' not in page.locator('#result-content').inner_text()
    assert page.locator('#result-panel').evaluate('el=>el.clientHeight')>=page.locator('.workspace').evaluate('el=>el.clientHeight')-55
    assert page.locator('#file-context').is_visible()
    assert page.locator('#result-actions').is_visible()
    assert page.locator('.brand-area').bounding_box()['height']<=84
    expect(page.locator('#ocr-panel')).to_be_hidden()
    for width,height in [(1440,1000),(768,1024),(390,844),(320,568),(1000,500)]:
        page.set_viewport_size({'width':width,'height':height})
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),(width,height,'horizontal')
        assert page.evaluate('document.documentElement.scrollHeight<=innerHeight'),(width,height,'page scroll')
        page.get_by_role('tab',name='Extracted text',exact=True).click()
        ocr=page.locator('.ocr-scroll')
        expect(ocr).to_be_visible()
        assert ocr.evaluate('el=>el.scrollHeight>el.clientHeight')
        ocr.evaluate('el=>el.scrollTop=120')
        assert ocr.evaluate('el=>el.scrollTop')>0
        expect(page.locator('#result-panel')).to_be_hidden()
        page.get_by_role('tab',name='Check result',exact=True).click()
        assert page.get_by_role('heading',name='Did not pass checks',exact=True).is_visible()
        if height<=600:
            content=page.locator('#result-content')
            assert content.evaluate('el=>el.scrollHeight>el.clientHeight')
            content.evaluate('el=>el.scrollTop=80')
            assert content.evaluate('el=>el.scrollTop')>0
        if width<=680:
            page.get_by_role('tab',name='Document',exact=True).click()
            expect(page.locator('#file-preview')).to_be_visible()
            expect(page.locator('#analysis-content')).to_be_hidden()
            page.get_by_role('tab',name='Check result',exact=True).click()
    page.set_viewport_size({'width':1440,'height':1000})
    page.get_by_role('tab',name='Check result',exact=True).focus()
    page.keyboard.press('ArrowRight')
    expect(page.locator('#ocr-panel')).to_be_visible()
    page.keyboard.press('ArrowRight')
    expect(page.locator('#result-panel')).to_be_visible()
    page.keyboard.press('End')
    expect(page.locator('#ocr-panel')).to_be_visible()
    page.keyboard.press('Home')
    expect(page.locator('#result-panel')).to_be_visible()
    for passed,status,title in [(True,'pass','Passed checks'),(False,'fail','Did not pass checks')]:
        scenario['record']=copy.deepcopy(base_record)
        scenario['record']['result'].update(passed=passed,status=status,score=12)
        if passed:
            scenario['record']['result']['checks']=[check for check in scenario['record']['result']['checks'] if check['code']!='facility_lookup']
        page.locator('#file-input').set_input_files(str(root/'samples/contoh-bukti-pembayaran.png'))
        expect(page.get_by_role('heading',name=title,exact=True)).to_be_visible()
        assert page.locator('#result-badge').inner_text()==('Passed' if passed else 'Not passed')
        assert page.get_by_text('Score 12/100',exact=True).is_visible()
        assert page.locator('[data-check=facility_lookup]').count()==1
        assert page.locator('.facility-lookup').count()==0
        if passed:
            assert page.locator('[data-check=facility_lookup] .criterion-points').count()==0
    # Hybrid search remains inside the existing facility criterion, including saved results.
    for saved in (False,True):
        for google_status in ('completed','quota_exceeded','upstream_error','schema_error'):
            scenario['record']=copy.deepcopy(base_record)
            result=scenario['record']['result']
            result['verification_signals']['directory_lookup'].update(
                facility_status='matched_live',lookup_provider='web_search_live',
                matched_record={'official_name':'Klinik Contoh','city':'Bekasi','source':'web_search_live'},
                lookup_attempts=[{'provider':'google_places_live','status':google_status,'candidate_count':0},
                                 {'provider':'web_search_live','status':'completed','candidate_count':1,'role':'fallback'}])
            facility=next(c for c in result['checks'] if c['code']=='facility_lookup')
            facility.update(status='pass',passed=True,points=4,assessment='Ditemukan',
                            detail='Nama dan lokasi cocok dengan Web Search Internal: Klinik Contoh (Bekasi).')
            if saved:
                result['checks'].remove(facility)
            page.evaluate('renderResult',scenario['record'])
            row=page.locator('[data-check=facility_lookup]')
            assert row.count()==1
            assert 'Web Search Internal' in row.inner_text()
            trace=row.locator('[data-search-trace]').inner_text()
            expected={'completed':'0 kandidat','quota_exceeded':'kuota tercapai',
                      'upstream_error':'layanan terganggu','schema_error':'format respons bermasalah'}[google_status]
            assert trace==f'Google Places: {expected} → Web Search (cadangan): 1 kandidat'
            assert page.locator('#result-badge').inner_text()=='Not passed'
            assert page.get_by_text('Score 95/100',exact=True).is_visible()
    for width,height in [(1440,1000),(390,844),(320,568)]:
        page.set_viewport_size({'width':width,'height':height})
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth && document.documentElement.scrollHeight<=innerHeight')
    page.set_viewport_size({'width':1440,'height':1000})
    page.screenshot(path='/tmp/rehat-hybrid-dashboard.png',animations='disabled')
    scenario['record']=copy.deepcopy(base_record)
    scenario['record'].update(state='failed',stage='failed',result=None,error='Layanan model belum dapat dihubungi dari server Medika.')
    page.locator('#file-input').set_input_files(str(root/'samples/contoh-bukti-pembayaran.png'))
    expect(page.get_by_role('heading',name='Processing failed',exact=True)).to_be_visible()
    assert page.locator('#result-badge').inner_text()=='Service issue'
    assert page.locator('#result-retry-box').is_visible()
    scenario['record']['error']='Jawaban model terpotong setelah percobaan ulang. Tidak ada keputusan yang disimpan sebagai hasil selesai.'
    page.locator('#file-input').set_input_files(str(root/'samples/contoh-bukti-pembayaran.png'))
    expect(page.get_by_text('The model response exceeded the output limit. No document verdict was produced. Please try again.',exact=True)).to_be_visible()
    assert page.locator('#result-badge').inner_text()=='Service issue'
    scenario['record']=copy.deepcopy(base_record)
    page.locator('#result-retry-button').click()
    expect(page.get_by_role('heading',name='Did not pass checks',exact=True)).to_be_visible()
    scenario['record']['filename']='contoh <img src=x onerror="window.__injected=true">.png'
    before=scenario['uploads'];scenario['poll_error']=True
    page.locator('#file-input').set_input_files(str(root/'samples/contoh-bukti-pembayaran.png'))
    expect(page.get_by_role('heading',name='Connection interrupted',exact=True)).to_be_visible(timeout=10000)
    scenario['poll_error']=False
    page.locator('#retry-button').click()
    expect(page.get_by_role('heading',name='Did not pass checks',exact=True)).to_be_visible()
    assert scenario['uploads']==before+1,'Reconnect must not upload the file again.'
    page.get_by_role('button',name='Delete result',exact=True).click()
    dialog=page.get_by_role('dialog',name='Delete this file and result?',exact=True)
    expect(dialog).to_be_visible()
    expect(page.get_by_role('button',name='Cancel',exact=True)).to_be_focused()
    assert page.locator('#delete-filename').text_content()==scenario['record']['filename']
    assert page.locator('#delete-filename img').count()==0 and not page.evaluate('window.__injected || false')
    assert not page.locator('#change-file').evaluate('el=>{el.focus();return document.activeElement===el;}')
    assert scenario['delete_requests']==0 and not scenario['removed']
    for width,height in [(1440,1000),(1268,708),(1000,500),(390,844),(320,568)]:
        page.set_viewport_size({'width':width,'height':height})
        page.wait_for_timeout(250)
        bounds=dialog.bounding_box()
        emblem=page.locator('.delete-emblem').bounding_box()
        assert bounds['x']>=0 and bounds['x']+bounds['width']<=width
        assert emblem['y']>=0 and bounds['y']+bounds['height']<=height
        assert dialog.evaluate('el=>el.scrollWidth<=el.clientWidth')
        for selector in ['#delete-cancel','#delete-confirm']:
            button=page.locator(selector).bounding_box()
            assert button['y']>=0 and button['y']+button['height']<=height
    page.get_by_role('button',name='Cancel',exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.locator('#delete-run')).to_be_focused()
    assert scenario['delete_requests']==0
    page.locator('#delete-run').click()
    page.keyboard.press('Escape')
    expect(dialog).to_be_hidden()
    assert scenario['delete_requests']==0
    page.locator('#delete-run').click()
    page.locator('#delete-close').click()
    expect(dialog).to_be_hidden()
    assert scenario['delete_requests']==0
    page.locator('#delete-run').click()
    page.locator('#delete-confirm').focus()
    page.keyboard.press('Tab')
    expect(page.locator('#delete-close')).to_be_focused()
    scenario['delete_error']=True
    page.locator('#delete-confirm').click()
    expect(page.locator('#delete-error')).to_be_visible()
    expect(dialog).to_be_visible()
    assert scenario['delete_requests']==1 and not scenario['removed']
    assert page.locator('#result-view').is_visible()
    assert not page.locator('#delete-cancel').is_disabled()
    scenario['delete_error']=False
    page.locator('#delete-confirm').evaluate('el=>{el.click();el.click();}')
    expect(page.get_by_role('heading',name='Check a sick leave letter',exact=True)).to_be_visible()
    expect(dialog).to_be_hidden()
    expect(page.locator('#add-file')).to_be_focused()
    assert scenario['delete_requests']==2,'A double click must not send two deletion requests.'
    assert scenario['removed']
    assert page.locator('#file-context').is_hidden() and page.locator('#result-actions').is_hidden()
    scenario['provider_ready']=False
    page.reload(wait_until='networkidle')
    expect(page.locator('#connection-notice')).to_be_visible()
    scenario['provider_ready']=True
    page.locator('#check-connection').click()
    expect(page.locator('#connection-notice')).to_be_hidden()
    page.emulate_media(reduced_motion='reduce')
    assert page.locator('.brand').evaluate('el=>getComputedStyle(el).animationName')=='none'
    assert page.locator('.scene-float').evaluate('el=>getComputedStyle(el).animationName')=='none'
    assert page.locator('#motion-toggle').count()==0
    doctor_fixture={
        'checks':[{'code':'doctor_lookup','kind':'weighted','status':'partial','assessment':'Indikasi keterkaitan di web','points':3,'max_points':4}],
        'verification_signals':{'directory_lookup':{'doctor_checked_at':'2026-12-09T08:00:00+00:00',
            'doctor_evidence':[
                {'source_url':'https://clinic.example.org/dokter/contoh','matched_title':'Profil <img src=x onerror="window.__injected=true">','evidence_level':'official_page_limited','location_status':'unknown','page_status':'read','source_date':None},
                {'source_url':'javascript:window.__injected=true','matched_title':'Unsafe link'},
                {'source_url':'https://clinic.example.org/dokter/contoh','matched_title':'Duplicate'}],
            'doctor_lookup_attempts':[{'provider':'web_search_live','status':'completed','candidate_count':2}]}}}
    page.evaluate('''fixture=>{const host=document.createElement('div');host.id='doctor-evidence-contract';document.body.append(host);renderConsiderations(host,fixture);}''',doctor_fixture)
    source=page.locator('#doctor-evidence-contract [data-doctor-source]')
    assert source.count()==1
    assert source.locator('a').get_attribute('href')=='https://clinic.example.org/dokter/contoh'
    assert source.locator('a').get_attribute('rel')=='noopener noreferrer'
    assert source.locator('a').get_attribute('referrerpolicy')=='no-referrer'
    assert source.locator('img').count()==0
    assert 'kecocokan kota belum dapat ditentukan' in source.inner_text()
    assert 'tanggal sumber tidak tersedia' in source.inner_text()
    assert page.locator('#doctor-evidence-contract [data-doctor-search-trace]').count()==1
    assert not page.evaluate('window.__injected || false')
    doctor_fixture['checks'][0].update(assessment='Dokter terkonfirmasi di faskes',status='pass',points=4)
    page.evaluate('''fixture=>{const host=document.querySelector('#doctor-evidence-contract');host.replaceChildren();renderConsiderations(host,fixture);}''',doctor_fixture)
    assert page.locator('#doctor-evidence-contract .criterion-status').inner_text()=='Indikasi keterkaitan di web (hasil lama)'
    assert page.locator('#doctor-evidence-contract .criterion-points').inner_text()=='4 / 4 points'
    # Counts refer to web results, never to confirmed doctors. Cover saved runs
    # without phase metadata, as well as current searches and service failures.
    doctor_fixture['checks'][0].update(assessment='Belum ditemukan di web',status='partial',points=0,detail='Old doctor lookup description.')
    directory=doctor_fixture['verification_signals']['directory_lookup']
    directory.update(doctor_lookup_status='not_found',doctor_evidence=[],doctor_matched_record=None,
        doctor_lookup_attempts=[{'provider':'web_search_live','status':'completed','candidate_count':0},
                               {'provider':'web_search_live','status':'completed','candidate_count':1,'role':'fallback'}])
    def render_doctor_fixture():
        page.evaluate('''fixture=>{const host=document.querySelector('#doctor-evidence-contract');host.replaceChildren();renderConsiderations(host,fixture);}''',doctor_fixture)
    render_doctor_fixture()
    row=page.locator('#doctor-evidence-contract [data-check=doctor_lookup]')
    trace=row.locator('[data-doctor-search-trace]')
    assert row.locator('.criterion-status').inner_text()=='Belum ada bukti yang cukup'
    assert 'tidak berarti dokter tidak bekerja di sana atau suratnya palsu' in row.inner_text()
    assert 'Pencarian nama dokter dan faskes tidak menemukan hasil web.' in trace.inner_text()
    assert 'Pencarian lanjutan menemukan 1 hasil web.' in trace.inner_text()
    assert 'belum cukup cocok untuk menjadi bukti profil atau tempat praktik dokter' in trace.inner_text()
    assert 'kandidat' not in row.inner_text().lower() and 'cadangan' not in row.inner_text().lower()
    assert row.locator('.criterion-points').inner_text()=='0 / 4 points'
    directory['doctor_lookup_attempts'][1]['phase']='doctor_city'
    render_doctor_fixture()
    assert 'Pencarian lebih luas dengan nama dokter dan kota menemukan 1 hasil web.' in trace.inner_text()
    directory.update(doctor_lookup_status='doctor_found_unlinked')
    render_doctor_fixture()
    assert row.locator('.criterion-status').inner_text()=='Tempat praktik belum terbukti'
    assert 'Profil dokter ditemukan di web' in row.inner_text()
    assert 'belum cukup cocok untuk menjadi bukti profil' not in trace.inner_text()
    directory.update(doctor_lookup_status='lookup_error',doctor_lookup_attempts=[
        {'provider':'web_search_live','status':'upstream_error','candidate_count':0,'phase':'doctor_facility'},
        {'provider':'web_search_live','status':'schema_error','candidate_count':0,'phase':'official_site'}])
    render_doctor_fixture()
    assert row.locator('.criterion-status').inner_text()=='Pencarian belum selesai'
    assert 'Pencarian di situs resmi faskes belum selesai karena layanan pencarian bermasalah.' in trace.inner_text()
    assert 'tidak menemukan hasil web' not in trace.inner_text()
    directory.update(doctor_lookup_status='quota_exceeded',doctor_lookup_attempts=[
        {'provider':'web_search_live','status':'quota_exceeded','candidate_count':0}])
    render_doctor_fixture()
    assert 'batas pemakaian layanan tercapai' in trace.inner_text()
    assert 'tidak menemukan hasil web' not in trace.inner_text()
    doctor_fixture['checks'][0].update(assessment='Tercantum pada sumber resmi',status='pass',points=4,
        detail='Nama dokter tercantum pada tabel jadwal dokter; identitas dan lokasi faskes cocok.')
    schedule_record={'source_url':'https://clinic.example.org/jadwal-dokter','matched_title':'Jadwal Dokter',
        'matched_snippet':'Hari Kerja: RABU; Nama Dokter: dr. Budi Santoso; Poli: Umum',
        'evidence_structure':'schedule_row','evidence_level':'official_page','location_source':'official_page_identity','location_status':'matched'}
    directory.update(doctor_lookup_status='matched_at_facility',doctor_matched_record=schedule_record,doctor_evidence=[schedule_record],
        doctor_lookup_attempts=[{'provider':'web_search_live','status':'completed','candidate_count':3,'phase':'official_site'},
                               {'provider':'official_page','status':'completed','phase':'official_roster'}])
    render_doctor_fixture()
    assert row.locator('.criterion-status').inner_text()=='Tercantum pada sumber resmi'
    assert 'Baris jadwal yang ditemukan: Hari Kerja: RABU; Nama Dokter: dr. Budi Santoso; Poli: Umum' in row.inner_text()
    assert 'Identitas dan lokasi faskes dicocokkan dari keterangan pada halaman sumber yang sama.' in row.inner_text()
    assert row.locator('[data-doctor-source] a').get_attribute('href')=='https://clinic.example.org/jadwal-dokter'
    assert row.locator('.criterion-points').inner_text()=='4 / 4 points'
    assert 'Halaman jadwal atau daftar dokter pada situs resmi faskes berhasil diperiksa.' in trace.inner_text()
    doctor_fixture['fields']={'doctor_name':'dr. Budi Santoso','facility_name':'Klinik Harapan'}
    for grade in (0,25,50,75,100,None):
        doctor_fixture['checks'][0].update(confidence=grade,excluded=grade is None,
            points=grade//25 if grade is not None else None,assessment='Bukti dokter',detail='Keterangan server',
            status='pass' if grade==100 else 'partial',lookup_status='lookup_error' if grade is None else 'matched_at_facility')
        render_doctor_fixture()
        assert row.locator('.doctor-confidence strong').inner_text()==(f'{grade}%' if grade is not None else 'N/A')
        assert row.locator('.criterion-heading .doctor-confidence').count()==1
        assert row.locator('.doctor-confidence strong').evaluate('el=>parseFloat(getComputedStyle(el).fontSize)')<=12
        assert row.locator('.doctor-insight').inner_text()
        assert 'Keterangan server' not in row.inner_text() and 'Hari Kerja' not in row.inner_text()
        assert not row.locator('.doctor-details').evaluate('el=>el.open')
        assert row.locator('.criterion-points').count()==int(grade is not None)
        if grade==100:
            assert row.locator('.doctor-insight').inner_text()=='dr. Budi Santoso tercantum dalam jadwal resmi Klinik Harapan.'
        if grade is None:
            assert 'terganggu' in row.locator('.doctor-insight').inner_text()
        row.locator('.doctor-details > summary').evaluate('el=>el.click()')
        assert 'Hari Kerja' in row.inner_text() and trace.is_hidden()
        row.locator('.doctor-history summary').evaluate('el=>el.click()')
        assert 'Halaman jadwal' in trace.inner_text()
        guide=row.locator('.doctor-guide')
        guide.locator('summary').evaluate('el=>el.click()')
        assert guide.locator('li b').all_text_contents()==['100%','75%','50%','25%','0%']
        assert guide.locator('li b').first.evaluate('el=>el.clientHeight <= Math.ceil(parseFloat(getComputedStyle(el).lineHeight))')
        assert guide.locator('[aria-current] b').all_text_contents()==([] if grade is None else [f'{grade}%'])
        assert row.locator('.doctor-scale').count()==0
    doctor_fixture['checks'][0].update(confidence=75,excluded=False,points=3,lookup_status='doctor_found_unlinked')
    directory.update(doctor_search_incomplete=True)
    render_doctor_fixture()
    assert 'Pencarian belum lengkap' in row.inner_text()
    for width in (320,390,1280):
        page.set_viewport_size({'width':width,'height':820})
        assert row.evaluate('el=>el.scrollWidth <= el.clientWidth')
        row.locator('.doctor-details > summary').evaluate('el=>el.click()')
        assert row.evaluate('el=>el.scrollWidth <= el.clientWidth')
        row.locator('.doctor-details > summary').evaluate('el=>el.click()')
    page.locator('#doctor-evidence-contract').evaluate('el=>el.remove()')
    assert all(url.startswith('http://rehat.test/') for url in requests)
    assert not errors,errors
    browser.close()
print(json.dumps({'server_verdict_and_score_preserved':True,'source_text_unchanged':True,'untrusted_text_safe':True,'viewport_and_inner_scrolling':'passed','network_recovery_no_duplicate_upload':'passed','delete_confirmation':'passed','font_local':True,'javascript_errors':errors}))
