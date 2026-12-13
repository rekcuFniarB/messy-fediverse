from django.urls import path
#from django.urls import include
from django.urls import reverse as d_reverse
from . import  controller

app_name = 'messy-fediverse'

urlpatterns = [
    path('', controller.main, name='root'),
    #path('.json', controller.root_json, name='root-json'),
    path('webfinger/', controller.webfinger, name='webfinger'),
    path('outbox/', controller.Outbox.as_view(), name='outbox'),
    path('global/', controller.GlobalFeed.as_view(), name='global_feed'),
    path('highlights/', controller.HighlightsFeed.as_view(), name='hightlights_feed'),
    path('inbox/', controller.Inbox.as_view(), name='inbox'),
    path('featured/', controller.featured, name='featured'),
    path('api/auth/', controller.auth, name='auth'),
    path('api/auth/token/', controller.auth_token, name='auth-token'),
    path('misc/', controller.MiscPageView.as_view(), name='misc-page'),
    path('followers/', controller.Followers.as_view(), name='followers'),
    path('following/', controller.Following.as_view(), name='following'),
    path('assholes/', controller.Blockers.as_view(), name='blockers'),
    path('lists/', controller.ListsIndex.as_view(), name='lists'),
    path('lists/<int:tag_id>/', controller.TagView.as_view(), name='list'),
    path('lists/<int:tag_id>/delete/', controller.TagDelete.as_view(), name='list-delete'),
    path('interact/', controller.Interact.as_view(), name='interact'),
    path('status/<path:rpath>/replies/', controller.RepliesView.as_view(), name='direct-replies'),
    path('status/<path:rpath>/', controller.Status.as_view(), name='status'),
    path('<path:rpath>/replies/', controller.RepliesView.as_view(), name='custom-page-replies'),
    path('replies/<path:rpath>/', controller.Replies.as_view(), name='replies'),
    path('replies<path:rpath>', controller.Replies.as_view(), name='replies_slashed_url'),
    path('unanswered/', controller.UnansweredFeedView.as_view(), name='unanswered'),
    path('<path:rpath>/', controller.dumb, name='dumb')
]

def reverse(name, args=None, kwargs=None):
    '''
    Django's url reverse wrapper
    '''
    if type(kwargs) is dict and 'rpath' in kwargs:
        kwargs['rpath'] = kwargs['rpath'].strip('/')
    
    result =  d_reverse(f'{app_name}:{name}', args=args, kwargs=kwargs)
    if result and result.endswith('//'):
        result = result.rstrip('/') + '/'
    
    return result
