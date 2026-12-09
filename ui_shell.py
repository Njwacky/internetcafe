"""Window shell and screen navigation mixin for Café Desk."""

import customtkinter as ctk

from app_ui import (
    BG, BORDER, FONT, INK, LIME, MUTED, SOFT, WHITE,
    button, card, entry, label,
)
from ctk_safety import safe_destroy
from version import __version__ as APP_BUILD
import cards_ui
import forms_ui
import print_ui
from collage_ui import PictureSheet
from sales_ui import show_reports


class UIShellMixin:
    """Build the main window shell and dispatch sidebar navigation."""

    def create_shell(self):
        self.grid_columnconfigure(1,weight=1); self.grid_rowconfigure(0,weight=1)
        side=ctk.CTkFrame(self,width=220,corner_radius=0,fg_color='#141B2A'); side.grid(row=0,column=0,sticky='nsew'); side.grid_propagate(False)
        brand=ctk.CTkFrame(side,fg_color='transparent'); brand.pack(fill='x',padx=23,pady=(29,35))
        self.brand_icon=ctk.CTkLabel(brand,text='',image=self.icon_images[self.business_icon]); self.brand_icon.pack(side='left',padx=(0,10))
        column=ctk.CTkFrame(brand,fg_color='transparent'); column.pack(side='left'); self.brand_label=ctk.CTkLabel(column,textvariable=self.business_name,text_color='white',font=ctk.CTkFont(family=FONT,size=17,weight='bold'),wraplength=150,justify='left'); self.brand_label.pack(anchor='w'); label(column,f'DOCUMENT STUDIO • v{APP_BUILD}',size=10,bold=True,color='#99A9C3').pack(anchor='w')
        label(side,'WORKSPACE',size=10,bold=True,color='#8FA1BF').pack(anchor='w',padx=25,pady=(0,9))
        info=ctk.CTkFrame(side,fg_color='#273248',corner_radius=12); info.pack(side='bottom',fill='x',padx=15,pady=12)
        label(info,'PRIVATE BY DEFAULT',size=10,bold=True,color='#B9FF70').pack(anchor='w',padx=13,pady=(12,3)); label(info,'Files stay on this computer\nunless you choose AI.\nUsage stats are opt-in.',size=11,color='#B9C7DC',justify='left').pack(anchor='w',padx=13,pady=(0,12))
        nav=ctk.CTkScrollableFrame(side,fg_color='transparent',corner_radius=0);nav.pack(side='top',fill='both',expand=True,padx=(6,0))
        for name,icon in [('Home','⌂'),('Price list','≡'),('PDF tools','▤'),('Bluetooth files',None),('Print station','⎙'),('Scan & images','▧'),('A4 picture sheets','▦'),('Career documents','✎'),('Cards & invitations','▭'),('Forms creator','⊞'),('Receipts','▣'),('PC time','◔'),('Sales reports','▧'),('Price settings','≡'),('Business settings','⚙'),('AI settings','✦'),('Projects & recovery','▣'),('About & contact','ⓘ'),('Help & privacy','?')]:
            btn_kw={'image':self.icon_images['bluetooth_nav_muted'],'compound':'left','text':f' {name}'} if icon is None else {'text':f'{icon}   {name}'}
            b=ctk.CTkButton(nav,height=38,anchor='w',corner_radius=10,fg_color='transparent',hover_color='#303C55',text_color='#C4D0E5',font=ctk.CTkFont(family=FONT,size=13,weight='bold'),command=lambda n=name:self.show(n),**btn_kw); b.pack(fill='x',padx=(5,4),pady=2); self.nav_buttons[name]=b
        main=ctk.CTkFrame(self,fg_color='transparent'); main.grid(row=0,column=1,sticky='nsew'); main.grid_rowconfigure(1,weight=1); main.grid_columnconfigure(0,weight=1)
        bar=ctk.CTkFrame(main,fg_color=BG,height=67); bar.grid(row=0,column=0,sticky='ew',padx=28); bar.grid_propagate(False)
        self.header_title=label(bar,'Home',size=20,bold=True); self.header_title.pack(side='left')
        button(bar,'Next customer',self.clear_customer,secondary=True,width=130,height=34).pack(side='right',pady=15)
        self.lock_staff_btn=button(bar,'',self.lock_staff,secondary=True,image=self.icon_images['lock_staff'],width=38,height=34)
        self.lock_staff_btn.pack(side='right',padx=(0,8),pady=15)
        self.lock_staff_btn.bind('<Enter>',lambda _e:self.status.set('Click to lock staff access & clear AI key' if self.staff_unlocked else 'Staff access is locked'))
        button(bar,'? Help',self.quick_help,secondary=True,width=80,height=34).pack(side='right',padx=(0,8),pady=15)
        button(bar,'Online Templates',self.open_online_templates,secondary=True,width=138,height=34).pack(side='right',padx=(0,8),pady=15)
        self.topbar_update_btn=button(bar,'↑ Update now',self.start_in_app_update,fg_color=LIME,hover_color='#A9EB65',text_color='#142018',width=144,height=34)
        ctk.CTkLabel(bar,textvariable=self.clock,text_color='#C4D0E5',font=ctk.CTkFont(family=FONT,size=12,weight='bold')).pack(side='right',padx=(0,20))
        self.container=ctk.CTkFrame(main,fg_color='transparent'); self.container.grid(row=1,column=0,sticky='nsew',padx=28,pady=(0,8))
        self.update_progress_panel=ctk.CTkFrame(main,fg_color=WHITE,corner_radius=10,border_width=1,border_color=BORDER)
        progress_row=ctk.CTkFrame(self.update_progress_panel,fg_color='transparent')
        progress_row.pack(fill='x',padx=14,pady=(9,4))
        self.update_progress_text=ctk.StringVar(value='Preparing update…')
        self.update_progress_percent=ctk.StringVar(value='Starting…')
        ctk.CTkLabel(progress_row,textvariable=self.update_progress_text,text_color=INK,font=ctk.CTkFont(family=FONT,size=11,weight='bold')).pack(side='left')
        ctk.CTkLabel(progress_row,textvariable=self.update_progress_percent,text_color=LIME,font=ctk.CTkFont(family=FONT,size=11,weight='bold')).pack(side='right')
        self.update_progress_bar=ctk.CTkProgressBar(self.update_progress_panel,height=8,corner_radius=4,fg_color=SOFT,progress_color=LIME,mode='determinate')
        self.update_progress_bar.pack(fill='x',padx=14,pady=(0,10))
        self.update_progress_panel.grid(row=2,column=0,sticky='ew',padx=30,pady=(0,6))
        self.update_progress_panel.grid_remove()
        self._update_progress_mode='determinate'
        footer=ctk.CTkFrame(main,fg_color='transparent',height=25); footer.grid(row=3,column=0,sticky='ew',padx=30,pady=(0,10)); label(footer,'●',size=10,color='#B9FF70').pack(side='left',padx=(0,5)); ctk.CTkLabel(footer,textvariable=self.status,text_color=MUTED,font=ctk.CTkFont(family=FONT,size=11)).pack(side='left')

    def show(self,name):
        if name in ('Business settings','Price settings','AI settings','Sales reports','PC time') and not self.require_staff(): return
        if self.current=='Scan & images' and self.ocr_editor and self.ocr_editor.winfo_exists(): self.ocr_text=self.ocr_editor.get('1.0','end-1c')
        self.ocr_editor=None
        if self.current=='Career documents':
            self.sync_career_entries()
            if self.doc_editor and self.doc_editor.winfo_exists(): self.doc_text=self.doc_editor.get('1.0','end-1c')
        if self.current=='Cards & invitations' and callable(getattr(self,'_sync_cards_hook',None)):
            try: self._sync_cards_hook()
            except Exception: pass
        if self.current=='Forms creator' and callable(getattr(self,'_sync_forms_hook',None)):
            try: self._sync_forms_hook()
            except Exception: pass
        self._sync_cards_hook=None; self._sync_forms_hook=None
        self.doc_editor=None; self.doc_preview_label=None; self.doc_preview_page_label=None; self.company_cell=None; self.role_label_widget=None; self.company_label_widget=None; self.long_fields={}; self.current=name; self.header_title.configure(text=name)
        for key,b in self.nav_buttons.items():
            active=(key==name)
            b.configure(fg_color='#344663' if active else 'transparent',text_color='white' if active else '#C4D0E5')
            if key=='Bluetooth files':
                b.configure(image=self.icon_images['bluetooth_nav' if active else 'bluetooth_nav_muted'])
        if getattr(self,'print_station',None) is not None: self.print_station.view=None
        for child in self.container.winfo_children(): safe_destroy(child)
        self.body=ctk.CTkScrollableFrame(self.container,fg_color='transparent',corner_radius=0); self.body.pack(fill='both',expand=True)
        {'Home':self.home,'Projects & recovery':self.projects_screen,'Help & privacy':self.help_screen,'About & contact':self.about_screen,'Price list':self.price_list_screen,'PDF tools':self.pdf_screen,'Bluetooth files':self.bluetooth_screen,'Print station':lambda:print_ui.show_print_station(self,self.body,card,label,button,entry),'Scan & images':self.scan_screen,'A4 picture sheets':lambda:PictureSheet(self,self.body,card,label,button),'Career documents':self.career_screen,'Cards & invitations':lambda:cards_ui.show_cards(self,self.body,card,label,button,entry),'Forms creator':lambda:forms_ui.show_forms(self,self.body,card,label,button,entry),'Receipts':self.receipt_screen,'PC time':self.pc_time_screen,'Sales reports':lambda:show_reports(self,self.body,card,label,button,entry),'Price settings':self.price_screen,'Business settings':self.business_screen,'AI settings':self.settings_screen}[name]()
        self._note_screen_visit(name)

    def heading(self,parent,title,subtitle):
        label(parent,title,size=24,bold=True).pack(anchor='w',pady=(2,3)); label(parent,subtitle,size=13,color=MUTED,wraplength=740,justify='left').pack(anchor='w',pady=(0,18))
