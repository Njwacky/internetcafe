"""Shared UI helpers and theme constants for Café Desk.

Extracted from app.py so screen mixin modules can use the same button scales,
colours, and widget factories without importing the monolithic app module.
"""

import tkinter as tk
import customtkinter as ctk

BG='#101522'; WHITE='#1B2333'; INK='#F2F4FA'; MUTED='#A2ACC5'; GREEN='#445A86'; GREEN_HOVER='#536B9D'; LIME='#B9FF70'; BORDER='#34415A'; SOFT='#303C55'; RED='#E89886'
FONT='Segoe UI'

# One metric for every screen: primary (the one thing to do), secondary (an equal
# alternative), ghost (small/utility, e.g. "Copy link"). Heights come from the
# scale instead of being hand-tuned per call, so rows line up and nothing is tiny.
BTN_HEIGHT={'primary':38,'secondary':38,'ghost':32}
BTN_PADX=10          # gap between buttons in a row
BTN_PADY=(0,10)      # gap below a button row
BTN_WRAP=620         # px before a button row wraps onto a second line


def label(parent,text,size=13,bold=False,color=INK,**kw):
    return ctk.CTkLabel(parent,text=text,text_color=color,font=ctk.CTkFont(family=FONT,size=size,weight='bold' if bold else 'normal'),**kw)


def button(parent,text,cmd,secondary=False,ghost=False,**kw):
    if ghost:
        opts=dict(text=text,command=cmd,corner_radius=9,height=BTN_HEIGHT['ghost'],
                  font=ctk.CTkFont(family=FONT,size=12,weight='normal'),
                  fg_color='transparent',hover_color=SOFT,text_color=MUTED,border_width=1,border_color=BORDER)
    elif secondary:
        opts=dict(text=text,command=cmd,corner_radius=10,height=BTN_HEIGHT['secondary'],
                  font=ctk.CTkFont(family=FONT,size=13,weight='bold'),
                  fg_color=SOFT,hover_color='#40506D',text_color='#E1E8F6')
    else:
        opts=dict(text=text,command=cmd,corner_radius=10,height=BTN_HEIGHT['primary'],
                  font=ctk.CTkFont(family=FONT,size=13,weight='bold'),
                  fg_color=GREEN,hover_color=GREEN_HOVER,text_color='white')
    opts.update(kw); return ctk.CTkButton(parent,**opts)


def button_row(parent,padx=None,pady=BTN_PADY,wrap=BTN_WRAP):
    """A transparent container for one horizontal group of buttons, with even gaps."""
    row=ctk.CTkFrame(parent,fg_color='transparent')
    row.pack(fill='x',padx=padx or 20,pady=pady)
    return row


def action_row(parent,primary=(),secondary=(),ghost=(),padx=20,pady=BTN_PADY,wrap=BTN_WRAP):
    """Lay out a card's actions as ONE ordered group on a consistent grid."""
    row=button_row(parent,padx=padx,pady=pady,wrap=wrap)
    for spec,opts in ((primary,{}),(secondary,{'secondary':True}),(ghost,{'ghost':True})):
        for text,cmd in spec:
            button(row,text,cmd,**opts).pack(side='left',padx=(0,BTN_PADX))
    return row


def utility_row(parent,padx=20,pady=(0,10)):
    """Small right-aligned utilities (Copy / Open) kept visually quieter than actions."""
    return button_row(parent,padx=padx,pady=pady)


def clear_label_image(widget,text=''):
    """Clear a CTkLabel's image completely (including the underlying Tk label)."""
    widget.configure(image=None,text=text)
    try:
        widget._label.configure(image='')
    except (AttributeError,tk.TclError):
        pass


def card(parent,**kw):
    return ctk.CTkFrame(parent,fg_color=WHITE,corner_radius=16,border_width=1,border_color=BORDER,**kw)


def entry(parent,placeholder='',**kw):
    return ctk.CTkEntry(parent,placeholder_text=placeholder,height=38,corner_radius=9,border_color=BORDER,fg_color='#121A29',text_color=INK,**kw)